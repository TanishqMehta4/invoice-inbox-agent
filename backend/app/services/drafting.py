"""Reply drafts.

Policy decides what a draft may contain; the model only decides how to phrase it, and
only when it is safe to let it:

* Look-alike domain, bank-change request or unverified sender -> fixed template that
  discloses nothing. The model is not asked.
* Otherwise the model writes the draft from a facts object built from our own records,
  and a grounding check rejects any draft that mentions an invoice number, amount or long
  number that is not in those facts, says a payment was made for an invoice that our
  records don't show as paid, or doesn't give an invoice's status in our exact words.
  A rejected or failed draft falls back to a template.

Either way a person reviews the draft before it can be sent.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.llm.client import LLMError
from app.llm.triagers import Triager
from app.schemas import EmailInput
from app.services.extraction import (
    extract_amounts,
    extract_invoice_numbers,
    format_money,
    invoice_key,
)

log = logging.getLogger(__name__)

_LONG_NUMBER = re.compile(r"\b\d{8,}\b")
# "has been paid", "was processed", "were sent", "we have already wired", ...
_PAYMENT_MADE = re.compile(
    r"\b(?:has|have|had|was|were)\s+(?:already\s+)?(?:been\s+)?"
    r"(?:paid|sent|processed|remitted|transferred|wired|released|issued|made|completed)\b"
    r"|\bwe\s+(?:have\s+)?(?:already\s+)?(?:paid|sent|remitted|transferred|wired|released)\b",
    re.IGNORECASE,
)
_PAYMENT_WORD = re.compile(
    r"\b(?:paid|payments?|remit\w*|ACH|wired?|transfer\w*|check|cheque)\b", re.IGNORECASE
)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass
class InvoiceFact:
    invoice_number: str
    amount: Decimal
    currency: str
    status: str
    invoice_date: date
    due_date: date
    scheduled_payment_date: date | None
    paid_at: date | None
    payment_reference: str | None


@dataclass
class DraftContext:
    email: EmailInput
    category: str
    company: str
    vendor_name: str | None
    sender_verified: bool
    payment_terms_days: int
    invoices: list[InvoiceFact]
    invoices_not_found: list[str]
    risk_flags: list[str]
    today: date = field(default_factory=date.today)


@dataclass
class DraftDecision:
    body: str
    source: str  # llm | template
    template: str | None
    flags: list[str] = field(default_factory=list)


def _d(value: date | None) -> str:
    return f"{value:%B} {value.day}, {value.year}" if value else ""


# Words that mark a sender name as a department or mailbox, not a person ("Northwind Fuel AR").
_NOT_A_PERSON = {
    "accounts", "ap", "ar", "billing", "finance", "invoices", "invoicing", "payable",
    "payments", "receivable", "receivables", "team", "office", "info", "support", "sales",
}  # fmt: skip


def _greeting(ctx: DraftContext) -> str:
    words = (ctx.email.from_name or "").split()
    first = words[0] if words else ""
    vendor_first = (ctx.vendor_name or "").split()[:1]
    if (
        not first
        or "@" in first
        or {w.lower().strip(".,") for w in words} & _NOT_A_PERSON
        or [first.lower()] == [w.lower() for w in vendor_first]  # "Summit Office Supply"
    ):
        return "Hello,"
    return f"Hi {first},"


def signature(company: str) -> str:
    return f"Accounts Payable\n{company}"


def facts_for_model(ctx: DraftContext) -> dict:
    """Only what the reply may use.

    Each invoice's status is the same sentence the templates use, so the model rephrases
    our wording instead of interpreting raw fields (given a bare invoice_date, a model
    called it the date the invoice was approved). Empty or irrelevant facts are left out,
    because a model tends to narrate whatever it is given ("we have no invoices on file").
    """
    remittance = ctx.category == "remittance_request"
    facts: dict = {"our_company": ctx.company}
    if ctx.vendor_name:
        facts["vendor"] = ctx.vendor_name
    if ctx.invoices:
        facts["invoices"] = [
            {
                "invoice_number": i.invoice_number,
                "amount": format_money(i.amount, i.currency),
                "status": _invoice_line(i, remittance, ctx.today),
            }
            for i in ctx.invoices
        ]
    if ctx.category == "invoice_submission":
        # A new invoice isn't on file yet; that's expected, not something to report.
        facts["new_invoices"] = (
            "are reviewed and, once approved, paid according to our net "
            f"{ctx.payment_terms_days}-day terms"
        )
    elif ctx.invoices_not_found:
        facts["invoices_we_could_not_find"] = ctx.invoices_not_found
    return facts


# --------------------------------------------------------------------------- templates


def _invoice_line(i: InvoiceFact, remittance: bool = False, today: date | None = None) -> str:
    amt = format_money(i.amount, i.currency)
    # One sentence each, due date first: given "...in an upcoming payment run. It is due ...",
    # a model joined the two as "...payment run, which is due ...", dating the run.
    due = f"{'was' if i.due_date < (today or date.today()) else 'is'} due {_d(i.due_date)}"
    if i.status == "paid":
        line = f"Invoice {i.invoice_number} ({amt}) was paid on {_d(i.paid_at)}"
        if i.payment_reference:
            line += f", payment reference {i.payment_reference}"
        return line + "."
    if remittance:
        return (
            f"Invoice {i.invoice_number} ({amt}) has not been paid yet, so there is no "
            "remittance for it."
        )
    if i.status == "scheduled":
        return (
            f"Invoice {i.invoice_number} ({amt}) is approved and scheduled for payment on "
            f"{_d(i.scheduled_payment_date)}."
        )
    if i.status == "approved":
        return (
            f"Invoice {i.invoice_number} ({amt}) {due}, and is approved for an upcoming "
            "payment run."
        )
    if i.status == "received":
        return f"Invoice {i.invoice_number} ({amt}) {due}, and is in review."
    if i.status == "disputed":
        return (
            f"Invoice {i.invoice_number} ({amt}) is on hold while we resolve a discrepancy. "
            "Our team will contact you about it."
        )
    return f"Invoice {i.invoice_number} could not be processed. Our team will contact you."


def template_draft(ctx: DraftContext) -> tuple[str, str]:
    """Returns (template name, body)."""
    flags = set(ctx.risk_flags)
    hello = _greeting(ctx)
    sign = signature(ctx.company)

    if "lookalike_domain" in flags:
        name = "security_hold"
        middle = (
            "Thank you for your message. We're unable to act on this request from this email "
            "address. Our accounts payable team will follow up through the contact details we "
            "have on file."
        )
    elif "bank_change_request" in flags or ctx.category == "bank_details_change":
        name = "bank_change"
        middle = (
            "Thank you for letting us know. For security, we never change payment details "
            "based on an email. A member of our accounts payable team will call you at the "
            "phone number we have on file to verify this request. Until it is verified, "
            "payments will continue to go to the account we already have."
        )
    elif not ctx.sender_verified:
        name = "unverified_sender"
        middle = (
            "Thank you for reaching out. For security, we can only share invoice and payment "
            "details with the billing contacts we have on file for a vendor. If you are a "
            "new contact, please ask your company's billing team to email us from their "
            "registered address, and we'll be happy to help."
        )
    elif ctx.category in ("payment_status", "remittance_request"):
        name = ctx.category
        remittance = ctx.category == "remittance_request"
        lines = [_invoice_line(i, remittance, ctx.today) for i in ctx.invoices]
        lines += [
            f"We couldn't find invoice {n} under your account. Could you send us a copy so "
            "we can look into it?"
            for n in ctx.invoices_not_found
        ]
        if not lines:
            lines = [
                "We're happy to check on this. Could you send us the invoice number(s) "
                "you're asking about?"
            ]
        middle = "Thanks for your email.\n\n" + "\n".join(lines)
    elif ctx.category == "invoice_submission":
        name = "invoice_submission"
        known = [i for i in ctx.invoices]
        if known:
            middle = "Thank you. We already have this invoice on file:\n\n" + "\n".join(
                _invoice_line(i, today=ctx.today) for i in known
            )
        else:
            middle = (
                "Thank you, we've received your invoice. It will be reviewed and, once "
                f"approved, paid according to our net {ctx.payment_terms_days}-day terms. "
                "We'll reach out if we need anything else."
            )
    elif ctx.category == "dispute":
        name = "dispute"
        about = ""
        if ctx.invoices:
            about = " on invoice " + ", ".join(i.invoice_number for i in ctx.invoices)
        middle = (
            f"Thank you for flagging this. We've logged the discrepancy{about}, and our "
            "accounts payable team will review it and get back to you within two business days."
        )
    else:
        name = "general"
        middle = (
            "Thank you for your email. Our accounts payable team will review it and "
            "follow up if anything is needed."
        )
    return name, _letter(hello, middle, sign)


def _letter(hello: str, middle: str, sign: str) -> str:
    return f"{hello}\n\n{middle}\n\nBest regards,\n{sign}"


# --------------------------------------------------------------------------- model drafts

# "Hi Dana,", "Hello Northwind Fuel Co.,", "Good day, Priya," at the very start.
_SALUTATION = re.compile(
    r"^\s*(?:hi|hello|hey|dear|greetings|good\s+(?:morning|afternoon|evening|day))\b"
    r"(?:,?\s*[^,\n!?]{0,40})?[,!:]\s*",
    re.IGNORECASE,
)
_CLOSINGS = {
    "best",
    "best regards",
    "kind regards",
    "warm regards",
    "regards",
    "best wishes",
    "sincerely",
    "thanks",
    "thank you",
    "many thanks",
    "cheers",
    "accounts payable",
    "accounts payable team",
    "the accounts payable team",
}


def _norm(line: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", line).lower().split())


def assemble_model_draft(raw: str, ctx: DraftContext) -> str | None:
    """Put our greeting and sign-off around the model's text, the same ones the templates
    use. The model is asked for the message only, but may add its own anyway (a model put
    the signature on the same line as its last sentence), so those are removed first."""
    company = _norm(ctx.company)
    closings = _CLOSINGS | {company, f"accounts payable {company}", f"{company} accounts payable"}
    lines = raw.strip().split("\n")
    while lines and (not lines[-1].strip() or _norm(lines[-1]) in closings):
        lines.pop()
    if lines:
        lines[-1] = re.sub(
            r"(?<=[.!?])\s+(?:the\s+)?accounts payable(?:\s+team)?(?:\s+"
            + re.escape(ctx.company)
            + r")?\s*$",
            "",
            lines[-1],
            flags=re.IGNORECASE,
        )
    middle = _SALUTATION.sub("", "\n".join(lines).strip(), count=1).strip()
    if not middle:
        return None
    middle = middle[0].upper() + middle[1:]
    return _letter(_greeting(ctx), middle, signature(ctx.company))


# --------------------------------------------------------------------------- grounding


def grounding_problems(body: str, ctx: DraftContext) -> list[str]:
    allowed_keys = {invoice_key(i.invoice_number) for i in ctx.invoices}
    allowed_keys |= {invoice_key(n) for n in ctx.invoices_not_found}
    allowed_amounts = {i.amount for i in ctx.invoices}
    allowed_numbers = {
        r
        for i in ctx.invoices
        if i.payment_reference
        for r in re.findall(r"\d{8,}", i.payment_reference)
    }

    problems: list[str] = []
    for n in extract_invoice_numbers(body):
        if invoice_key(n) not in allowed_keys:
            problems.append(f"invoice {n} is not in the facts")
    for a in extract_amounts(body):
        if a not in allowed_amounts:
            problems.append(f"amount {a} is not in the facts")
    for n in _LONG_NUMBER.findall(body):
        if n not in allowed_numbers:
            problems.append(f"long number {n} is not in the facts")
    problems += _payment_claim_problems(body, ctx)
    problems += _status_problems(body, ctx)
    return problems


def _status_problems(body: str, ctx: DraftContext) -> list[str]:
    """Where an invoice stands is ours to say, so the draft must carry each status sentence
    word for word; the model writes only what goes around it. Paraphrases drifted: "approved"
    became "scheduled for payment in an upcoming run", and "due" moved from the invoice to
    the payment run. A status reply must cover every invoice asked about; any other reply,
    each invoice it mentions."""
    remittance = ctx.category == "remittance_request"
    every = ctx.category in ("payment_status", "remittance_request")
    mentioned = {invoice_key(n) for n in extract_invoice_numbers(body)}
    text = _flat(body)
    return [
        f"status of invoice {i.invoice_number} is not in our words"
        for i in ctx.invoices
        if (every or invoice_key(i.invoice_number) in mentioned)
        and _flat(_invoice_line(i, remittance, ctx.today)) not in text
    ]


# Differences that can't change the meaning: punctuation, case and these words
# ("paid on December 10, with payment reference ...").
_FILLER = {"a", "an", "and", "it", "the", "with", "on"}


def _flat(text: str) -> str:
    words = re.sub(r"\W+", " ", text.lower()).split()
    return " " + " ".join(w for w in words if w not in _FILLER) + " "


def _payment_claim_problems(body: str, ctx: DraftContext) -> list[str]:
    """A sentence saying a payment was made may only be about invoices we show as paid.
    If it names no invoice, every invoice the email is about must be paid. This catches an
    email that talks the model into "confirming" a payment, using the invoice's real amount."""
    paid = {invoice_key(i.invoice_number) for i in ctx.invoices if i.status == "paid"}
    on_file = {invoice_key(i.invoice_number) for i in ctx.invoices}
    problems: list[str] = []
    for sentence in _SENTENCE_BREAK.split(body):
        if not (_PAYMENT_MADE.search(sentence) and _PAYMENT_WORD.search(sentence)):
            continue
        named = {invoice_key(n) for n in extract_invoice_numbers(sentence)}
        about = named or on_file
        if not about or not about <= paid:
            problems.append(f"says a payment was made, but our records don't: {sentence.strip()!r}")
    return problems


def decide_draft(ctx: DraftContext, triager: Triager) -> DraftDecision:
    flags = set(ctx.risk_flags)
    model_allowed = (
        ctx.sender_verified
        and not flags
        & {
            "lookalike_domain",
            "bank_change_request",
        }
        and ctx.category != "bank_details_change"
    )

    if model_allowed:
        try:
            raw = triager.write_draft(ctx.email, facts_for_model(ctx), signature(ctx.company))
        except LLMError as exc:
            log.warning("Draft generation failed, using template: %s", exc)
            name, body = template_draft(ctx)
            return DraftDecision(body, "template", name, ["llm_failed"])
        body = assemble_model_draft(raw, ctx) if raw else None
        if body:
            problems = grounding_problems(body, ctx)
            if not problems:
                return DraftDecision(body, "llm", None)
            log.warning("Draft failed grounding check: %s", problems)
            name, tbody = template_draft(ctx)
            return DraftDecision(tbody, "template", name, ["draft_grounding_failed"])

    name, body = template_draft(ctx)
    return DraftDecision(body, "template", name)
