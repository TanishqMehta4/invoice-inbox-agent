"""Nothing is sent without a person's approval, and an approved reply is sent once."""

from __future__ import annotations

import threading

from sqlalchemy import text

from app.api import drafts as drafts_api
from app.auth import Principal
from app.db import tenant_session
from app.mail.base import SendError
from app.services import approvals
from tests.conftest import ACME_KEY, auth, draft_for_subject, drain, tenant_id

SUBJECT = "Payment status for INV-1042 and INV-1057"


def outbox_count(owner) -> int:
    return owner.execute(text("SELECT count(*) FROM demo_outbox")).scalar()


def test_triage_never_sends_anything(owner):
    drain()
    assert outbox_count(owner) == 0
    statuses = owner.execute(text("SELECT DISTINCT status FROM drafts")).scalars().all()
    assert statuses == ["pending"]


def test_approve_sends_the_reviewed_text_once(client, owner):
    drain()
    draft = draft_for_subject(owner, SUBJECT)
    edited = draft["body"].replace("Thanks for your email.", "Thanks for checking in, Dana.")

    r = client.post(
        f"/api/drafts/{draft['id']}/approve", json={"body": edited}, headers=auth(ACME_KEY)
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "sent"
    assert r.json()["reviewed_by_email"] == "maria@acme-logistics.example"

    sent = owner.execute(text("SELECT to_address, subject, body FROM demo_outbox")).one()
    assert sent.to_address == "billing@lonestarfreight.example"
    assert sent.subject == f"Re: {SUBJECT}"
    assert sent.body == edited

    owner.expire_all()
    stored = draft_for_subject(owner, SUBJECT)
    assert stored["original_body"] == draft["body"]  # kept for evals / feedback
    actions = (
        owner.execute(
            text("SELECT action FROM audit_log WHERE entity_id = :d ORDER BY id"),
            {"d": str(draft["id"])},
        )
        .scalars()
        .all()
    )
    assert actions == ["draft_approved", "reply_sent"]

    again = client.post(f"/api/drafts/{draft['id']}/approve", headers=auth(ACME_KEY))
    assert again.status_code == 409
    assert outbox_count(owner) == 1


def test_two_reviewers_approving_at_once_send_one_reply(owner):
    drain()
    draft = draft_for_subject(owner, SUBJECT)
    acme = tenant_id(owner, "acme")
    user_id = owner.execute(
        text("SELECT id FROM users WHERE tenant_id = :t"), {"t": acme}
    ).scalar_one()
    principal = Principal(user_id, acme, "maria@acme-logistics.example", "Maria")

    results: list[str] = []
    barrier = threading.Barrier(4)

    def approve() -> None:
        barrier.wait()
        with tenant_session(acme) as s:
            try:
                approvals.approve_and_send(
                    s, draft["id"], principal, approvals.default_provider_factory
                )
                results.append("sent")
            except approvals.DraftConflict:
                results.append("conflict")

    threads = [threading.Thread(target=approve) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["conflict", "conflict", "conflict", "sent"]
    assert outbox_count(owner) == 1


def test_rejected_draft_cannot_be_sent(client, owner):
    drain()
    draft = draft_for_subject(owner, SUBJECT)
    r = client.post(
        f"/api/drafts/{draft['id']}/reject",
        json={"reason": "Will call instead"},
        headers=auth(ACME_KEY),
    )
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    r = client.post(f"/api/drafts/{draft['id']}/approve", headers=auth(ACME_KEY))
    assert r.status_code == 409
    assert outbox_count(owner) == 0


def test_editing_a_pending_draft(client, owner):
    drain()
    draft = draft_for_subject(owner, SUBJECT)
    r = client.patch(
        f"/api/drafts/{draft['id']}", json={"body": "Hi Dana, new text."}, headers=auth(ACME_KEY)
    )
    assert r.status_code == 200
    assert r.json()["body"] == "Hi Dana, new text."
    assert r.json()["status"] == "pending"
    assert outbox_count(owner) == 0


class FailingProvider:
    def prepare_reply(self, email, draft):
        return f"prepared-{draft.id}"

    def send_prepared(self, email, draft):
        raise SendError("mail server unavailable")


def test_send_failure_is_recorded_and_retry_sends_once(client, owner, monkeypatch):
    drain()
    draft = draft_for_subject(owner, SUBJECT)

    monkeypatch.setattr(drafts_api, "provider_factory", lambda s, m: FailingProvider())
    r = client.post(f"/api/drafts/{draft['id']}/approve", headers=auth(ACME_KEY))
    assert r.status_code == 502
    owner.expire_all()
    failed = draft_for_subject(owner, SUBJECT)
    assert failed["status"] == "send_failed"
    assert "mail server unavailable" in failed["last_error"]
    assert failed["provider_draft_id"] == f"prepared-{draft['id']}"

    # A failed send can be retried as-is, but not silently rewritten.
    r = client.post(
        f"/api/drafts/{draft['id']}/approve",
        json={"body": "different text"},
        headers=auth(ACME_KEY),
    )
    assert r.status_code == 409

    monkeypatch.setattr(drafts_api, "provider_factory", approvals.default_provider_factory)
    r = client.post(f"/api/drafts/{draft['id']}/approve", headers=auth(ACME_KEY))
    assert r.status_code == 200 and r.json()["status"] == "sent"
    assert outbox_count(owner) == 1
