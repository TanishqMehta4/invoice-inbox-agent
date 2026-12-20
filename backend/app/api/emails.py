from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.auth import Principal, get_db, get_principal
from app.config import get_settings
from app.models import AuditLog, Draft, Email, Invoice, Mailbox, Tenant, TriageResult, User, Vendor
from app.schemas import (
    AuditOut,
    DraftOut,
    EmailDetail,
    EmailListItem,
    InboundEmail,
    InvoiceOut,
    Me,
    Stats,
    TriageOut,
)
from app.services.extraction import invoice_key
from app.services.pipeline import ingest_email
from app.services.risk import FLAG_DESCRIPTIONS

router = APIRouter(prefix="/api", tags=["emails"])

_URGENCY_RANK = case(
    (TriageResult.urgency == "high", 0), (TriageResult.urgency == "medium", 1), else_=2
)
_RISK_RANK = case(
    (TriageResult.risk_level == "high", 0), (TriageResult.risk_level == "medium", 1), else_=2
)


def _latest_draft_status():
    return (
        select(Draft.status)
        .where(Draft.email_id == Email.id)
        .order_by(Draft.created_at.desc())
        .limit(1)
        .scalar_subquery()
    )


@router.get("/me", response_model=Me)
def me(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> Me:
    tenant = db.execute(select(Tenant).where(Tenant.id == principal.tenant_id)).scalar_one()
    return Me(
        user_id=principal.user_id,
        email=principal.email,
        display_name=principal.display_name,
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        demo_mode=get_settings().demo_mode,
    )


@router.get("/emails", response_model=list[EmailListItem])
def list_emails(
    view: str = Query("needs_review", pattern="^(needs_review|sent|rejected|all)$"),
    limit: int = Query(100, ge=1, le=500),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[EmailListItem]:
    draft_status = _latest_draft_status().label("draft_status")
    q = (
        select(Email, TriageResult, draft_status)
        .outerjoin(TriageResult, TriageResult.email_id == Email.id)
        .where(Email.tenant_id == principal.tenant_id)
    )
    if view == "needs_review":
        q = q.where(
            or_(
                _latest_draft_status().in_(["pending", "send_failed", "sending"]),
                Email.status.in_(["received", "failed"]),
            )
        ).order_by(
            # most pressing first: the worse of risk and urgency, then risk breaks ties
            func.least(_RISK_RANK, _URGENCY_RANK),
            _RISK_RANK,
            Email.received_at.desc(),
        )
    elif view == "sent":
        q = q.where(_latest_draft_status() == "sent").order_by(Email.received_at.desc())
    elif view == "rejected":
        q = q.where(_latest_draft_status() == "rejected").order_by(Email.received_at.desc())
    else:
        q = q.order_by(Email.received_at.desc())

    rows = db.execute(q.limit(limit)).all()
    return [
        EmailListItem(
            id=e.id,
            from_address=e.from_address,
            from_name=e.from_name,
            subject=e.subject,
            received_at=e.received_at,
            status=e.status,
            category=t.category if t else None,
            urgency=t.urgency if t else None,
            risk_level=t.risk_level if t else None,
            summary=t.summary if t else None,
            draft_status=ds,
        )
        for e, t, ds in rows
    ]


@router.get("/emails/{email_id}", response_model=EmailDetail)
def get_email(
    email_id: uuid.UUID,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> EmailDetail:
    email = db.execute(
        select(Email).where(Email.id == email_id, Email.tenant_id == principal.tenant_id)
    ).scalar_one_or_none()
    if email is None:
        raise HTTPException(404, "Email not found")

    triage_out = None
    invoices: list[InvoiceOut] = []
    triage = db.execute(
        select(TriageResult).where(TriageResult.email_id == email.id)
    ).scalar_one_or_none()
    if triage:
        vendor_name = None
        if triage.vendor_id:
            vendor_name = db.execute(
                select(Vendor.name).where(Vendor.id == triage.vendor_id)
            ).scalar_one_or_none()
        triage_out = TriageOut.model_validate(triage, from_attributes=True).model_copy(
            update={
                "vendor_name": vendor_name,
                "risk_details": {f: FLAG_DESCRIPTIONS.get(f, f) for f in triage.risk_flags},
            }
        )
        keys = [invoice_key(n) for n in triage.invoice_numbers]
        if keys:
            q = (
                select(Invoice, Vendor.name)
                .join(Vendor, Vendor.id == Invoice.vendor_id)
                .where(Invoice.tenant_id == principal.tenant_id, Invoice.invoice_key.in_(keys))
            )
            if triage.vendor_id:
                q = q.where(Invoice.vendor_id == triage.vendor_id)
            for inv, vname in db.execute(q).all():
                invoices.append(
                    InvoiceOut.model_validate(
                        {
                            **{
                                c: getattr(inv, c)
                                for c in InvoiceOut.model_fields
                                if c != "vendor_name"
                            },
                            "vendor_name": vname,
                        }
                    )
                )

    draft_out = None
    row = db.execute(
        select(Draft, User.email)
        .outerjoin(User, User.id == Draft.reviewed_by)
        .where(Draft.email_id == email.id)
        .order_by(Draft.created_at.desc())
        .limit(1)
    ).first()
    if row:
        draft, reviewer = row
        draft_out = DraftOut.model_validate(draft, from_attributes=True).model_copy(
            update={"reviewed_by_email": reviewer}
        )

    entity_ids = [str(email.id)] + ([str(draft_out.id)] if draft_out else [])
    history = (
        db.execute(
            select(AuditLog)
            .where(AuditLog.tenant_id == principal.tenant_id, AuditLog.entity_id.in_(entity_ids))
            .order_by(AuditLog.created_at, AuditLog.id)
        )
        .scalars()
        .all()
    )

    return EmailDetail(
        id=email.id,
        from_address=email.from_address,
        from_name=email.from_name,
        subject=email.subject,
        body_text=email.body_text,
        received_at=email.received_at,
        status=email.status,
        triage=triage_out,
        invoices=invoices,
        draft=draft_out,
        history=[AuditOut.model_validate(h) for h in history],
    )


@router.get("/stats", response_model=Stats)
def stats(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> Stats:
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    pending = db.execute(
        select(func.count())
        .select_from(Draft)
        .where(Draft.tenant_id == principal.tenant_id, Draft.status.in_(["pending", "send_failed"]))
    ).scalar_one()
    high = db.execute(
        select(func.count())
        .select_from(Draft)
        .join(TriageResult, TriageResult.email_id == Draft.email_id)
        .where(
            and_(
                Draft.tenant_id == principal.tenant_id,
                Draft.status == "pending",
                TriageResult.risk_level == "high",
            )
        )
    ).scalar_one()
    sent_today = db.execute(
        select(func.count())
        .select_from(Draft)
        .where(
            Draft.tenant_id == principal.tenant_id, Draft.status == "sent", Draft.sent_at >= today
        )
    ).scalar_one()
    total = db.execute(
        select(func.count()).select_from(Email).where(Email.tenant_id == principal.tenant_id)
    ).scalar_one()
    return Stats(
        pending_review=pending, high_risk_pending=high, sent_today=sent_today, total_emails=total
    )


# --------------------------------------------------------------------------- demo only


@router.post("/demo/inbound", status_code=202)
def simulate_inbound(
    payload: InboundEmail,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict:
    """Pretend an email just arrived in this tenant's demo mailbox."""
    if not get_settings().demo_mode:
        raise HTTPException(404, "Not found")
    mailbox = (
        db.execute(
            select(Mailbox).where(
                Mailbox.tenant_id == principal.tenant_id, Mailbox.provider == "demo"
            )
        )
        .scalars()
        .first()
    )
    if mailbox is None:
        raise HTTPException(409, "This tenant has no demo mailbox")
    email_id = ingest_email(
        db,
        tenant_id=principal.tenant_id,
        mailbox_id=mailbox.id,
        provider_message_id=f"demo-{uuid.uuid4()}",
        from_address=payload.from_address,
        from_name=payload.from_name,
        subject=payload.subject,
        body=payload.body,
        received_at=datetime.now(UTC),
    )
    db.commit()
    return {"email_id": str(email_id), "status": "queued"}
