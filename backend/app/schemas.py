"""Pydantic models: what the model must return, and what the API returns."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Category = Literal[
    "payment_status",
    "invoice_submission",
    "remittance_request",
    "dispute",
    "bank_details_change",
    "other",
]
Urgency = Literal["low", "medium", "high"]


# --------------------------------------------------------------------------- model I/O


class EmailInput(BaseModel):
    from_address: str
    from_name: str = ""
    subject: str = ""
    body: str = ""


class TriageOutput(BaseModel):
    """The structured output we require from the model. Anything else is rejected."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    urgency: Urgency
    summary: str = Field(min_length=1, max_length=400)
    invoice_numbers: list[str] = Field(max_length=20)
    requested_action: str = Field(max_length=300)


class DraftOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=2000)


# --------------------------------------------------------------------------- API


class Me(BaseModel):
    user_id: uuid.UUID
    email: str
    display_name: str
    tenant_id: uuid.UUID
    tenant_name: str
    demo_mode: bool


class InvoiceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    invoice_number: str
    vendor_name: str
    po_number: str | None
    amount: Decimal
    currency: str
    status: str
    invoice_date: date
    due_date: date
    scheduled_payment_date: date | None
    paid_at: date | None
    payment_reference: str | None


class TriageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    category: str
    urgency: str
    summary: str
    requested_action: str
    invoice_numbers: list[str]
    sender_verified: bool
    vendor_name: str | None = None
    risk_level: str
    risk_flags: list[str]
    risk_details: dict[str, str] = {}
    model: str
    prompt_version: str
    latency_ms: int


class DraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    body: str
    original_body: str
    source: str
    template: str | None
    flags: list[str]
    reviewed_by_email: str | None = None
    reviewed_at: datetime | None
    reject_reason: str | None
    sent_at: datetime | None
    last_error: str | None
    created_at: datetime


class EmailListItem(BaseModel):
    id: uuid.UUID
    from_address: str
    from_name: str
    subject: str
    received_at: datetime
    status: str
    category: str | None
    urgency: str | None
    risk_level: str | None
    summary: str | None
    draft_status: str | None


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    actor: str
    action: str
    details: dict
    created_at: datetime


class EmailDetail(BaseModel):
    id: uuid.UUID
    from_address: str
    from_name: str
    subject: str
    body_text: str
    received_at: datetime
    status: str
    triage: TriageOut | None
    invoices: list[InvoiceOut]
    draft: DraftOut | None
    history: list[AuditOut]


class DraftEdit(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


class ApproveRequest(BaseModel):
    # The reviewer may send an edited body in the same call that approves it.
    body: str | None = Field(default=None, min_length=1, max_length=5000)


class RejectRequest(BaseModel):
    reason: str = Field(default="", max_length=500)


class InboundEmail(BaseModel):
    from_address: str = Field(min_length=3, max_length=320)
    from_name: str = Field(default="", max_length=200)
    subject: str = Field(default="", max_length=500)
    body: str = Field(min_length=1, max_length=20000)


class Stats(BaseModel):
    pending_review: int
    high_risk_pending: int
    sent_today: int
    total_emails: int
