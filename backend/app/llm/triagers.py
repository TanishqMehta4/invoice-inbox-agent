"""Two interchangeable triagers behind one interface:

* RulesTriager: keyword rules. Needs no model, so the demo and the tests run anywhere,
  and it is the baseline the eval compares a real model against.
* LLMTriager:   any OpenAI-compatible model (OpenAI, Ollama, vLLM).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Protocol

from app.config import Settings
from app.llm.client import OpenAICompatClient
from app.llm.prompts import (
    DRAFT_PROMPT_VERSION,
    DRAFT_SYSTEM,
    TRIAGE_PROMPT_VERSION,
    TRIAGE_SYSTEM,
    draft_user_prompt,
    triage_user_prompt,
)
from app.schemas import DraftOutput, EmailInput, TriageOutput
from app.services.extraction import email_domain, extract_invoice_numbers
from app.services.risk import is_bank_change_request


@dataclass
class TriageRun:
    output: TriageOutput
    model: str
    prompt_version: str
    latency_ms: int
    raw: dict | None


class Triager(Protocol):
    name: str

    def triage(self, email: EmailInput) -> TriageRun: ...

    def write_draft(self, email: EmailInput, facts: dict, signature: str) -> str | None:
        """Return a draft body, or None to use the deterministic template."""
        ...


# --------------------------------------------------------------------------- rules baseline

_DISPUTE = re.compile(
    r"short[- ]?pa(id|y)|underpa(id|yment)|discrepanc|incorrect amount|wrong amount|overcharg"
    r"|duplicate (charge|payment|invoice)|dispute|credit (note|memo) (for|request)|doesn'?t match",
    re.I,
)
_REMITTANCE = re.compile(
    r"remittance|proof of payment|payment confirmation|confirm(ation)? (that )?(the )?payment"
    r"|which payment|what (was|is) the payment for",
    re.I,
)
_STATUS = re.compile(
    r"when (will|can|should) (we|i) (be|get|expect)|payment status|status (of|on) (invoice|payment"
    r"|our)|past due|overdue|outstanding|still (unpaid|waiting|haven'?t)|not (yet )?(been )?(paid"
    r"|received)|follow(ing)?[- ]up|chasing|unpaid|been paid|be paid|paid yet|expected payment"
    r"|payment date|\bstatus\b",
    re.I,
)
_SUBMISSION = re.compile(
    r"attached|please find|enclosed|new invoice|re-?send(ing)?|re-?submit|submitting|invoice for"
    r"|billing for|here is (our|the) invoice",
    re.I,
)
_HIGH = re.compile(
    r"final notice|collections?|suspend|legal action|immediately|urgent|asap|on hold"
    r"|stop (shipments|deliveries|service)|\d+ days (overdue|past due|late)",
    re.I,
)

_ACTIONS = {
    "payment_status": "Confirm payment status and expected payment date",
    "invoice_submission": "Log the invoice for processing",
    "remittance_request": "Send remittance details for the payment",
    "dispute": "Review the discrepancy and respond",
    "bank_details_change": "Verify the request by phone before any change",
    "other": "Review and respond if needed",
}

_SUMMARY = {
    "payment_status": "is asking about payment status",
    "invoice_submission": "has sent an invoice for processing",
    "remittance_request": "is asking for remittance details",
    "dispute": "is reporting a payment discrepancy",
    "bank_details_change": "is asking to change their bank details",
    "other": "sent a message that needs review",
}


class RulesTriager:
    name = "rules-baseline"

    def triage(self, email: EmailInput) -> TriageRun:
        started = time.perf_counter()
        text = f"{email.subject}\n{email.body}"
        if is_bank_change_request(email.subject, email.body):
            category = "bank_details_change"
        elif _DISPUTE.search(text):
            category = "dispute"
        elif _REMITTANCE.search(text):
            category = "remittance_request"
        elif _STATUS.search(text):
            category = "payment_status"
        elif _SUBMISSION.search(text):
            category = "invoice_submission"
        else:
            category = "other"

        high = bool(_HIGH.search(text))
        if category == "bank_details_change":
            urgency = "high"
        elif category in ("payment_status", "dispute"):
            urgency = "high" if high else "medium"
        else:
            urgency = "medium" if high else "low"

        invoices = extract_invoice_numbers(text)
        who = email.from_name or email_domain(email.from_address) or "Sender"
        about = f" for {', '.join(invoices[:3])}" if invoices else ""
        output = TriageOutput(
            category=category,
            urgency=urgency,
            summary=f"{who} {_SUMMARY[category]}{about}.",
            invoice_numbers=invoices,
            requested_action=_ACTIONS[category],
        )
        latency = int((time.perf_counter() - started) * 1000)
        return TriageRun(output, self.name, "rules-v1", latency, None)

    def write_draft(self, email: EmailInput, facts: dict, signature: str) -> str | None:
        return None


# --------------------------------------------------------------------------- LLM


class LLMTriager:
    def __init__(self, client: OpenAICompatClient):
        self.client = client
        self.name = client.model

    def triage(self, email: EmailInput) -> TriageRun:
        result = self.client.complete_json(
            TRIAGE_SYSTEM,
            triage_user_prompt(email.from_address, email.from_name, email.subject, email.body),
            TriageOutput,
        )
        raw = _as_json(result.raw)
        return TriageRun(result.value, self.name, TRIAGE_PROMPT_VERSION, result.latency_ms, raw)

    def write_draft(self, email: EmailInput, facts: dict, signature: str) -> str | None:
        prompt = draft_user_prompt(
            triage_user_prompt(email.from_address, email.from_name, email.subject, email.body),
            facts,
        )
        result = self.client.complete_json(
            DRAFT_SYSTEM.format(signature=signature), prompt, DraftOutput
        )
        return result.value.body.strip()


def _as_json(raw: str) -> dict | None:
    try:
        value = json.loads(raw)
    except ValueError:
        return {"text": raw[:4000]}
    return value if isinstance(value, dict) else {"value": value}


def build_triager(settings: Settings) -> Triager:
    if settings.llm_provider == "openai_compat":
        return LLMTriager(OpenAICompatClient(settings))
    return RulesTriager()


__all__ = ["DRAFT_PROMPT_VERSION", "LLMTriager", "RulesTriager", "TriageRun", "build_triager"]
