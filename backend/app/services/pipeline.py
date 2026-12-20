"""Ingest -> triage -> draft. Nothing in this module can send an email."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.llm.client import LLMError
from app.llm.triagers import RulesTriager, Triager
from app.models import AuditLog, Draft, Email, Invoice, Job, Tenant, TriageResult, Vendor
from app.schemas import EmailInput
from app.services.drafting import DraftContext, InvoiceFact, decide_draft
from app.services.extraction import extract_amounts, extract_invoice_numbers, invoice_key
from app.services.risk import RiskAssessment, check_sender, is_bank_change_request

log = logging.getLogger(__name__)

URGENCY_ORDER = {"low": 0, "medium": 1, "high": 2}


def audit(
    session: Session,
    tenant_id: uuid.UUID,
    actor: str,
    action: str,
    entity: str,
    entity_id: object,
    **details: object,
) -> None:
    session.add(
        AuditLog(
            tenant_id=tenant_id,
            actor=actor,
            action=action,
            entity=entity,
            entity_id=str(entity_id),
            details=details,
        )
    )


def enqueue(
    session: Session, tenant_id: uuid.UUID, kind: str, payload: dict, dedupe_key: str
) -> None:
    """Insert a job unless one with the same dedupe key already exists. Webhooks are
    delivered at least once, so duplicates are expected and harmless."""
    session.execute(
        insert(Job)
        .values(tenant_id=tenant_id, kind=kind, payload=payload, dedupe_key=dedupe_key)
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
    )


def ingest_email(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    mailbox_id: uuid.UUID,
    provider_message_id: str,
    from_address: str,
    from_name: str,
    subject: str,
    body: str,
    received_at: datetime,
    conversation_id: str | None = None,
) -> uuid.UUID:
    """Store an inbound email once and queue it for triage. Returns the email id."""
    email_id = session.execute(
        insert(Email)
        .values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            mailbox_id=mailbox_id,
            provider_message_id=provider_message_id,
            conversation_id=conversation_id,
            from_address=from_address.strip().lower(),
            from_name=from_name.strip(),
            subject=subject.strip(),
            body_text=body,
            received_at=received_at,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "mailbox_id", "provider_message_id"])
        .returning(Email.id)
    ).scalar_one_or_none()

    if email_id is None:  # already ingested
        return session.execute(
            select(Email.id).where(
                Email.tenant_id == tenant_id,
                Email.mailbox_id == mailbox_id,
                Email.provider_message_id == provider_message_id,
            )
        ).scalar_one()

    audit(
        session, tenant_id, "system", "email_received", "email", email_id, from_address=from_address
    )
    enqueue(
        session,
        tenant_id,
        "triage_email",
        {"email_id": str(email_id)},
        dedupe_key=f"triage:{email_id}",
    )
    return email_id


def triage_email(session: Session, email_id: uuid.UUID, triager: Triager) -> None:
    """Classify an email, check it against our records and risk rules, and write a draft
    for a person to review. Safe to run twice: a triaged email is left alone."""
    email = session.get(Email, email_id)
    if email is None:
        raise LookupError(f"email {email_id} not found for this tenant")
    if email.status == "triaged":
        return
    tenant_id = email.tenant_id
    tenant = session.execute(select(Tenant).where(Tenant.id == tenant_id)).scalar_one()

    vendors = session.execute(select(Vendor).where(Vendor.tenant_id == tenant_id)).scalars().all()
    sender = check_sender(email.from_address, [(v.id, v.email_domains) for v in vendors])
    vendor = next((v for v in vendors if v.id == sender.vendor_id), None)

    email_input = EmailInput(
        from_address=email.from_address,
        from_name=email.from_name,
        subject=email.subject,
        body=email.body_text,
    )
    risk = RiskAssessment()
    try:
        run = triager.triage(email_input)
    except LLMError as exc:
        log.warning("Triage model failed for %s, falling back to rules: %s", email_id, exc)
        run = RulesTriager().triage(email_input)
        run.model = f"{triager.name} -> rules fallback"
        risk.add("llm_failed")
    out = run.output

    # Invoice numbers: union of what the model saw and what the regexes saw.
    text = f"{email.subject}\n{email.body_text}"
    numbers: dict[str, str] = {}
    for n in [*out.invoice_numbers, *extract_invoice_numbers(text)]:
        numbers.setdefault(invoice_key(n), n)

    invoices: list[tuple[Invoice, str]] = []
    if numbers:
        q = (
            select(Invoice, Vendor.name)
            .join(Vendor, Vendor.id == Invoice.vendor_id)
            .where(Invoice.tenant_id == tenant_id, Invoice.invoice_key.in_(numbers))
        )
        if sender.verified:
            q = q.where(Invoice.vendor_id == sender.vendor_id)
        invoices = [(row[0], row[1]) for row in session.execute(q).all()]
    found_keys = {inv.invoice_key for inv, _ in invoices}
    not_found = [n for k, n in numbers.items() if k not in found_keys]

    if is_bank_change_request(email.subject, email.body_text):
        risk.add("bank_change_request")
    if sender.lookalike_of:
        risk.add("lookalike_domain")
    elif not sender.verified:
        risk.add("unverified_sender")
    # A newly submitted invoice is expected to be unknown; anywhere else it's worth a look.
    if sender.verified and not_found and out.category != "invoice_submission":
        risk.add("invoice_not_found")
    amounts = extract_amounts(text)
    if invoices and amounts and not set(amounts) & {inv.amount for inv, _ in invoices}:
        risk.add("amount_mismatch")

    urgency = out.urgency
    if risk.level == "high" and URGENCY_ORDER[urgency] < URGENCY_ORDER["high"]:
        urgency = "high"

    triage = TriageResult(
        tenant_id=tenant_id,
        email_id=email.id,
        category=out.category,
        urgency=urgency,
        summary=out.summary,
        requested_action=out.requested_action,
        invoice_numbers=list(numbers.values()),
        vendor_id=sender.vendor_id,
        sender_verified=sender.verified,
        risk_level=risk.level,
        risk_flags=list(risk.flags),
        model=run.model,
        prompt_version=run.prompt_version,
        latency_ms=run.latency_ms,
        raw_output=run.raw,
    )
    session.add(triage)

    ctx = DraftContext(
        email=email_input,
        category=out.category,
        company=tenant.name,
        vendor_name=vendor.name if vendor else None,
        sender_verified=sender.verified,
        payment_terms_days=vendor.payment_terms_days if vendor else 30,
        invoices=[
            InvoiceFact(
                inv.invoice_number,
                inv.amount,
                inv.currency,
                inv.status,
                inv.invoice_date,
                inv.due_date,
                inv.scheduled_payment_date,
                inv.paid_at,
                inv.payment_reference,
            )
            for inv, _ in invoices
        ]
        if sender.verified
        else [],
        invoices_not_found=not_found if sender.verified else [],
        risk_flags=list(risk.flags),
    )
    decision = decide_draft(ctx, triager)
    for f in decision.flags:
        risk.add(f)
    triage.risk_flags = list(risk.flags)
    triage.risk_level = risk.level

    draft = Draft(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        email_id=email.id,
        status="pending",
        body=decision.body,
        original_body=decision.body,
        source=decision.source,
        template=decision.template,
        flags=decision.flags,
    )
    session.add(draft)
    email.status = "triaged"
    session.flush()

    audit(
        session,
        tenant_id,
        "agent",
        "email_triaged",
        "email",
        email.id,
        category=out.category,
        urgency=urgency,
        risk_flags=list(risk.flags),
        model=run.model,
    )
    audit(
        session,
        tenant_id,
        "agent",
        "draft_created",
        "email",
        email.id,
        draft_id=str(draft.id),
        source=decision.source,
        template=decision.template,
    )
    session.commit()
