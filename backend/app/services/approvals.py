"""The human approval step. This is the ONLY code path that sends email.

approve_and_send():
  1. Claims the draft with one conditional UPDATE (pending/send_failed -> sending) and
     commits. Two reviewers clicking Approve at once: exactly one UPDATE matches a row, the
     other gets a conflict. Nothing is sent before a person's approval is on record.
  2. Prepares the reply once and stores its provider id, then sends it. Send calls are
     never retried automatically; a failure becomes 'send_failed' for a person to retry,
     and the retry re-sends the same prepared reply, so it can't produce a duplicate.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from app.auth import Principal
from app.mail.base import MailProvider
from app.models import Draft, Email, Mailbox
from app.services.pipeline import audit

log = logging.getLogger(__name__)

ProviderFactory = Callable[[Session, Mailbox], MailProvider]


class DraftNotFound(LookupError):
    pass


class DraftConflict(RuntimeError):
    pass


class SendFailed(RuntimeError):
    pass


def _get_draft(session: Session, draft_id: uuid.UUID) -> Draft:
    draft = session.get(Draft, draft_id, populate_existing=True)
    if draft is None:
        raise DraftNotFound(str(draft_id))
    return draft


def edit_draft(session: Session, draft_id: uuid.UUID, body: str, user: Principal) -> Draft:
    result = session.execute(
        update(Draft)
        .where(Draft.id == draft_id, Draft.status == "pending")
        .values(body=body, updated_at=func.now())
        .returning(Draft.id)
    ).first()
    if result is None:
        draft = _get_draft(session, draft_id)
        raise DraftConflict(f"Only pending drafts can be edited (this one is {draft.status}).")
    audit(session, user.tenant_id, user.email, "draft_edited", "draft", draft_id)
    session.commit()
    return _get_draft(session, draft_id)


def reject_draft(session: Session, draft_id: uuid.UUID, reason: str, user: Principal) -> Draft:
    result = session.execute(
        update(Draft)
        .where(Draft.id == draft_id, Draft.status.in_(["pending", "send_failed"]))
        .values(
            status="rejected",
            reviewed_by=user.user_id,
            reviewed_at=func.now(),
            reject_reason=reason or None,
            updated_at=func.now(),
        )
        .returning(Draft.email_id)
    ).first()
    if result is None:
        draft = _get_draft(session, draft_id)
        raise DraftConflict(f"This draft is already {draft.status}.")
    audit(
        session,
        user.tenant_id,
        user.email,
        "draft_rejected",
        "draft",
        draft_id,
        email_id=str(result.email_id),
        reason=reason,
    )
    session.commit()
    return _get_draft(session, draft_id)


def approve_and_send(
    session: Session,
    draft_id: uuid.UUID,
    user: Principal,
    provider_factory: ProviderFactory,
    body: str | None = None,
) -> Draft:
    current = _get_draft(session, draft_id)
    if body is not None and body != current.body and current.status != "pending":
        raise DraftConflict("A draft whose send failed can be retried or rejected, not edited.")

    # 1. Claim it. Only one caller can move it out of pending/send_failed.
    values: dict = {
        "status": "sending",
        "reviewed_by": user.user_id,
        "reviewed_at": func.now(),
        "last_error": None,
        "updated_at": func.now(),
    }
    if body is not None:
        values["body"] = body
    claimed = session.execute(
        update(Draft)
        .where(Draft.id == draft_id, Draft.status.in_(["pending", "send_failed"]))
        .values(**values)
        .returning(Draft.id)
    ).first()
    if claimed is None:
        draft = _get_draft(session, draft_id)
        raise DraftConflict(f"This draft is already {draft.status}.")
    draft = _get_draft(session, draft_id)
    audit(
        session,
        user.tenant_id,
        user.email,
        "draft_approved",
        "draft",
        draft_id,
        email_id=str(draft.email_id),
        edited=draft.body != draft.original_body,
    )
    session.commit()

    # 2. Send it.
    email = session.get(Email, draft.email_id)
    mailbox = session.get(Mailbox, email.mailbox_id) if email else None
    if email is None or mailbox is None:
        raise DraftNotFound("email or mailbox missing")
    provider = provider_factory(session, mailbox)
    try:
        if not draft.provider_draft_id:
            draft.provider_draft_id = provider.prepare_reply(email, draft)
            session.commit()
        sent_id = provider.send_prepared(email, draft)
    except Exception as exc:  # noqa: BLE001 - any provider failure is recorded, not raised raw
        session.rollback()
        draft = _get_draft(session, draft_id)
        draft.status = "send_failed"
        draft.last_error = str(exc)[:500]
        audit(
            session,
            user.tenant_id,
            "system",
            "send_failed",
            "draft",
            draft_id,
            error=str(exc)[:500],
        )
        session.commit()
        log.warning("Send failed for draft %s: %s", draft_id, exc)
        raise SendFailed(str(exc)) from exc

    draft.status = "sent"
    draft.sent_at = func.now()
    draft.provider_sent_id = sent_id
    audit(
        session,
        user.tenant_id,
        "system",
        "reply_sent",
        "draft",
        draft_id,
        email_id=str(draft.email_id),
        to=email.from_address,
    )
    session.commit()
    return _get_draft(session, draft_id)


def default_provider_factory(session: Session, mailbox: Mailbox) -> MailProvider:
    if mailbox.provider == "demo":
        from app.mail.demo import DemoMailProvider

        return DemoMailProvider(session)
    if mailbox.provider == "graph":
        from app.mail.graph import GraphMailProvider

        return GraphMailProvider.from_settings()
    raise ValueError(f"Unknown mail provider {mailbox.provider}")


__all__ = [
    "DraftConflict",
    "DraftNotFound",
    "SendFailed",
    "approve_and_send",
    "default_provider_factory",
    "edit_draft",
    "reject_draft",
]
