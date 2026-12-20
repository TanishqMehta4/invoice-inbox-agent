from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import Principal, get_db, get_principal
from app.models import Draft, User
from app.schemas import ApproveRequest, DraftEdit, DraftOut, RejectRequest
from app.services import approvals

router = APIRouter(prefix="/api/drafts", tags=["drafts"])

# Swapped out in tests to simulate provider failures.
provider_factory = approvals.default_provider_factory


def _out(db: Session, draft: Draft) -> DraftOut:
    reviewer = None
    if draft.reviewed_by:
        reviewer = db.execute(select(User.email).where(User.id == draft.reviewed_by)).scalar()
    return DraftOut.model_validate(draft, from_attributes=True).model_copy(
        update={"reviewed_by_email": reviewer}
    )


def _call(fn, *args, **kwargs) -> Draft:  # noqa: ANN001
    try:
        return fn(*args, **kwargs)
    except approvals.DraftNotFound as exc:
        raise HTTPException(404, "Draft not found") from exc
    except approvals.DraftConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except approvals.SendFailed as exc:
        raise HTTPException(502, f"Approved, but sending failed: {exc}") from exc


@router.patch("/{draft_id}", response_model=DraftOut)
def edit(
    draft_id: uuid.UUID,
    payload: DraftEdit,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> DraftOut:
    return _out(db, _call(approvals.edit_draft, db, draft_id, payload.body, principal))


@router.post("/{draft_id}/approve", response_model=DraftOut)
def approve(
    draft_id: uuid.UUID,
    payload: ApproveRequest | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> DraftOut:
    body = payload.body if payload else None
    draft = _call(approvals.approve_and_send, db, draft_id, principal, provider_factory, body)
    return _out(db, draft)


@router.post("/{draft_id}/reject", response_model=DraftOut)
def reject(
    draft_id: uuid.UUID,
    payload: RejectRequest | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> DraftOut:
    reason = payload.reason if payload else ""
    return _out(db, _call(approvals.reject_draft, db, draft_id, reason, principal))
