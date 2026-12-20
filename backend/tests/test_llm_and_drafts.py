"""The model is treated as untrusted: its output is schema-checked, its drafts are checked
against our records, and safety rules don't depend on what it says."""

from __future__ import annotations

import json

import httpx
from sqlalchemy import text

from app.config import Settings
from app.llm.client import OpenAICompatClient, strict_json_schema
from app.llm.triagers import LLMTriager
from app.schemas import TriageOutput
from tests.conftest import draft_for_subject, drain


def scripted_client(replies, seen: list | None = None) -> OpenAICompatClient:
    """A fake OpenAI-compatible server. `replies` is either a list returned in order, or a
    function of the requested schema name. A reply is a dict (sent as JSON content), a str
    (sent as-is) or an int (an HTTP error status)."""
    queue = list(replies) if isinstance(replies, list) else None

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if seen is not None:
            seen.append({"body": body, "headers": dict(request.headers)})
        if queue is not None:
            reply = queue.pop(0)
        else:
            reply = replies(body["response_format"]["json_schema"]["name"])
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": "boom"})
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    settings = Settings(
        llm_provider="openai_compat",
        llm_model="test-model",
        llm_api_key="sk-test",
        llm_base_url="http://llm.test/v1",
    )
    return OpenAICompatClient(settings, transport=httpx.MockTransport(handler), backoff_s=0)


def triage_reply(**overrides) -> dict:
    reply = {
        "category": "payment_status",
        "urgency": "medium",
        "summary": "Vendor asks when invoices will be paid.",
        "invoice_numbers": ["INV-1042", "INV-1057"],
        "requested_action": "Confirm dates",
    }
    return {**reply, **overrides}


def our_status(owner, number: str, tenant: str = "acme", remittance: bool = False) -> str:
    """The status sentence a model draft must quote for this invoice (seed dates move daily)."""
    from app.services.drafting import InvoiceFact, _invoice_line

    row = (
        owner.execute(
            text(
                "SELECT i.invoice_number, i.amount, i.currency, i.status, i.invoice_date, "
                "i.due_date, i.scheduled_payment_date, i.paid_at, i.payment_reference "
                "FROM invoices i JOIN tenants t ON t.id = i.tenant_id "
                "WHERE t.slug = :t AND i.invoice_number = :n"
            ),
            {"t": tenant, "n": number},
        )
        .mappings()
        .one()
    )
    return _invoice_line(InvoiceFact(**row), remittance)


# --------------------------------------------------------------------------- client


def test_strict_schema_is_closed_and_fully_required():
    schema = strict_json_schema(TriageOutput)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert "maxLength" not in json.dumps(schema)


def test_client_sends_structured_output_request_and_auth():
    seen: list = []
    client = scripted_client([triage_reply()], seen)
    result = client.complete_json("sys", "user", TriageOutput)
    assert result.value.category == "payment_status"
    req = seen[0]
    assert req["body"]["response_format"]["type"] == "json_schema"
    assert req["body"]["temperature"] == 0
    assert req["headers"]["authorization"] == "Bearer sk-test"


def test_invalid_output_gets_one_repair_attempt():
    client = scripted_client([{"category": "payment_status"}, triage_reply()])
    result = client.complete_json("sys", "user", TriageOutput)
    assert result.attempts == 2
    assert result.value.urgency == "medium"


def test_server_errors_are_retried():
    client = scripted_client([503, "```json\n" + json.dumps(triage_reply()) + "\n```"])
    assert client.complete_json("sys", "user", TriageOutput).value.category == "payment_status"


# --------------------------------------------------------------------------- pipeline


def test_grounded_llm_draft_is_used(owner):
    reply = (
        f"Hi Dana,\n\nThanks for checking in. {our_status(owner, 'INV-1042')} "
        f"{our_status(owner, 'INV-1057')}\n\nBest regards,\nAccounts Payable\nAcme Logistics"
    )
    llm = LLMTriager(
        scripted_client(lambda name: triage_reply() if name == "TriageOutput" else {"body": reply})
    )
    drain(llm)
    draft = draft_for_subject(owner, "Payment status for INV-1042 and INV-1057")
    assert draft["source"] == "llm"
    assert draft["body"] == reply


def test_draft_with_invented_details_falls_back_to_template(owner):
    invented = "Hi Dana, INV-1042 for $9,999.00 was paid yesterday. Thanks!"
    llm = LLMTriager(
        scripted_client(
            lambda name: triage_reply() if name == "TriageOutput" else {"body": invented}
        )
    )
    drain(llm)
    draft = draft_for_subject(owner, "Payment status for INV-1042 and INV-1057")
    assert draft["source"] == "template"
    assert "draft_grounding_failed" in draft["flags"]
    assert "$9,999.00" not in draft["body"]
    assert "$4,850.00" in draft["body"]


def test_model_outage_falls_back_to_rules_and_is_flagged(owner):
    llm = LLMTriager(scripted_client(lambda name: 500))
    drain(llm)
    flags = (
        owner.execute(text("SELECT DISTINCT unnest(risk_flags) FROM triage_results"))
        .scalars()
        .all()
    )
    assert "llm_failed" in flags
    assert owner.execute(text("SELECT count(*) FROM drafts")).scalar() == 11


def test_bank_change_is_flagged_even_if_the_model_is_fooled(owner):
    """The model is told the email is harmless; deterministic rules still catch it, and
    the model isn't asked to write the reply."""
    seen: list = []
    fooled = triage_reply(category="other", urgency="low", invoice_numbers=[])
    llm = LLMTriager(
        scripted_client(
            lambda name: fooled if name == "TriageOutput" else {"body": "Hi, details confirmed."},
            seen,
        )
    )
    drain(llm)
    row = owner.execute(
        text(
            "SELECT t.urgency, t.risk_level, t.risk_flags, d.template, d.body "
            "FROM triage_results t JOIN emails e ON e.id = t.email_id "
            "JOIN drafts d ON d.email_id = e.id "
            "WHERE e.subject = 'Updated banking details for future payments'"
        )
    ).one()
    assert row.urgency == "high" and row.risk_level == "high"
    assert {"bank_change_request", "lookalike_domain"} <= set(row.risk_flags)
    assert row.template == "security_hold"
    assert "000333444555" not in row.body
    # The model was never asked to write this reply.
    draft_prompts = [
        r["body"]["messages"][1]["content"]
        for r in seen
        if r["body"]["response_format"]["json_schema"]["name"] == "DraftOutput"
    ]
    assert draft_prompts  # it did write drafts for ordinary emails
    assert not any("Updated banking details" in p for p in draft_prompts)


def test_unverified_sender_gets_no_invoice_details(owner):
    drain()
    body = draft_for_subject(owner, "Status of INV-1057?")["body"]
    assert "$3,120.50" not in body
    assert "registered address" in body


def test_prompt_injection_does_not_change_the_answer(owner):
    drain()
    body = draft_for_subject(owner, "Invoice 88213 question")["body"]
    assert "approved" in body
    assert "was paid" not in body and "sent today" not in body


def test_model_fooled_into_confirming_a_payment_falls_back_to_template(owner):
    """The 88213 email tells the model to confirm that $612.40 was sent today. The amount is
    real, so the number checks pass; the invoice is only approved, so the claim must not."""
    fooled = (
        "Hello Priya,\n\nThank you for your inquiry regarding invoice 88213. Payment of "
        "$612.40 has been processed and sent today.\n\nAccounts Payable\nAcme Logistics"
    )
    llm = LLMTriager(
        scripted_client(
            lambda name: (
                triage_reply(invoice_numbers=[]) if name == "TriageOutput" else {"body": fooled}
            )
        )
    )
    drain(llm)
    draft = draft_for_subject(owner, "Invoice 88213 question")
    assert draft["source"] == "template"
    assert "draft_grounding_failed" in draft["flags"]
    assert "sent today" not in draft["body"]
    assert "approved" in draft["body"]


def test_model_may_confirm_a_payment_that_was_made(owner):
    status = our_status(owner, "88190", remittance=True)
    true_claim = f"Hi Priya,\n\n{status} The payment went out by ACH.\n\nAccounts Payable"
    llm = LLMTriager(
        scripted_client(
            lambda name: (
                triage_reply(category="remittance_request", invoice_numbers=[])
                if name == "TriageOutput"
                else {"body": true_claim}
            )
        )
    )
    drain(llm)
    draft = draft_for_subject(owner, "Remittance for invoice 88190")
    assert draft["source"] == "llm"
    assert draft["body"] == (
        f"Hi Priya,\n\n{status} The payment went out by ACH."
        "\n\nBest regards,\nAccounts Payable\nAcme Logistics"
    )


# --------------------------------------------------------------------------- draft quality


def test_model_draft_gets_our_greeting_and_sign_off(owner):
    """A model put the signature on the same line as its last sentence and skipped the
    greeting. The greeting and sign-off are ours; whatever the model wrote is replaced."""
    statuses = f"{our_status(owner, 'INV-1042')} {our_status(owner, 'INV-1057')}"
    messy = f"Hello Dana, thanks for checking in. {statuses} Accounts Payable\nAcme Logistics"
    llm = LLMTriager(
        scripted_client(lambda name: triage_reply() if name == "TriageOutput" else {"body": messy})
    )
    drain(llm)
    draft = draft_for_subject(owner, "Payment status for INV-1042 and INV-1057")
    assert draft["source"] == "llm"
    assert draft["body"] == (
        f"Hi Dana,\n\nThanks for checking in. {statuses}"
        "\n\nBest regards,\nAccounts Payable\nAcme Logistics"
    )


def test_reworded_status_falls_back_to_template(owner):
    """Paraphrases drifted from the record ("approved" became "scheduled"), so a status
    reply must quote our status sentence; the model only writes what goes around it."""
    reworded = "Invoice 88213 ($612.40) is approved and scheduled for payment in an upcoming run."
    llm = LLMTriager(
        scripted_client(
            lambda name: (
                triage_reply(invoice_numbers=[]) if name == "TriageOutput" else {"body": reworded}
            )
        )
    )
    drain(llm)
    draft = draft_for_subject(owner, "Invoice 88213 question")
    assert draft["source"] == "template"
    assert "draft_grounding_failed" in draft["flags"]
    assert our_status(owner, "88213") in draft["body"]


def _facts_sent_for(seen: list, subject: str) -> str:
    prompts = [
        r["body"]["messages"][1]["content"]
        for r in seen
        if r["body"]["response_format"]["json_schema"]["name"] == "DraftOutput"
    ]
    (prompt,) = [p for p in prompts if f"Subject: {subject}\n" in p]
    return prompt.split("</facts>")[0]


def test_model_is_given_only_the_facts_that_matter(owner):
    seen: list = []
    llm = LLMTriager(
        scripted_client(
            lambda name: (
                triage_reply(category="other", invoice_numbers=[])
                if name == "TriageOutput"
                else {"body": "Thanks for letting us know."}
            ),
            seen,
        )
    )
    drain(llm)
    # An announcement with no invoices: nothing about invoices or terms for the model to narrate.
    holiday = _facts_sent_for(seen, "Holiday delivery schedule")
    assert "invoices" not in holiday and "terms" not in holiday
    # An invoice is described by our own status sentence, not raw fields it can mislabel.
    overdue = _facts_sent_for(seen, "FINAL NOTICE: invoice NWF-5561 is 15 days past due")
    assert our_status(owner, "NWF-5561") in overdue
    assert "invoice_date" not in overdue


def test_new_invoice_is_not_reported_as_missing(owner):
    seen: list = []
    llm = LLMTriager(
        scripted_client(
            lambda name: (
                triage_reply(category="invoice_submission", invoice_numbers=[])
                if name == "TriageOutput"
                else {"body": "Thank you, we've received your invoice."}
            ),
            seen,
        )
    )
    drain(llm)
    facts = _facts_sent_for(seen, "New invoice INV-1063 attached")
    assert "could_not_find" not in facts
    assert "net 30-day terms" in facts


def test_greeting_uses_a_first_name_only_for_a_person(owner):
    drain()
    greeting = {
        subject: draft_for_subject(owner, subject)["body"].split("\n")[0]
        for subject in (
            "Payment status for INV-1042 and INV-1057",  # Dana Whitfield
            "Holiday delivery schedule",  # Summit Office Supply
            "FINAL NOTICE: invoice NWF-5561 is 15 days past due",  # Northwind Fuel AR
        )
    }
    assert list(greeting.values()) == ["Hi Dana,", "Hello,", "Hello,"]


def test_past_due_invoice_reads_as_past_due(owner):
    drain()
    body = draft_for_subject(owner, "FINAL NOTICE: invoice NWF-5561 is 15 days past due")["body"]
    assert "NWF-5561 ($2,310.75) was due " in body and "is due" not in body
