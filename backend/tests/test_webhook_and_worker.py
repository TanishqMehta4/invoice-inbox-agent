from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.llm.triagers import RulesTriager
from app.mail.base import FetchedMessage
from app.worker import process_one
from tests.conftest import tenant_id

STATE = "correct-client-state"


def make_subscription(owner) -> uuid.UUID:
    acme = tenant_id(owner, "acme")
    mailbox_id = uuid.uuid4()
    owner.execute(
        text(
            "INSERT INTO mailboxes (id, tenant_id, provider, address) "
            "VALUES (:id, :t, 'graph', 'ap@acme.example.com')"
        ),
        {"id": mailbox_id, "t": acme},
    )
    owner.execute(
        text(
            "INSERT INTO graph_subscriptions (id, tenant_id, mailbox_id, "
            "client_state_hash, expires_at) VALUES ('sub-1', :t, :m, :h, :e)"
        ),
        {
            "t": acme,
            "m": mailbox_id,
            "h": hashlib.sha256(STATE.encode()).hexdigest(),
            "e": datetime.now(UTC) + timedelta(days=2),
        },
    )
    owner.commit()
    return mailbox_id


def notification(state: str, message_id: str = "AAMk-1") -> dict:
    return {
        "value": [
            {
                "subscriptionId": "sub-1",
                "clientState": state,
                "changeType": "created",
                "resourceData": {"id": message_id},
            }
        ]
    }


def graph_jobs(owner) -> int:
    return owner.execute(
        text("SELECT count(*) FROM jobs WHERE kind = 'fetch_graph_message'")
    ).scalar()


def test_validation_handshake_echoes_token(client):
    r = client.post("/webhooks/graph?validationToken=abc%20123")
    assert r.status_code == 200
    assert r.text == "abc 123"
    assert r.headers["content-type"].startswith("text/plain")


def test_wrong_client_state_is_ignored(client, owner):
    make_subscription(owner)
    r = client.post("/webhooks/graph", json=notification("guess"))
    assert r.status_code == 202
    assert graph_jobs(owner) == 0


def test_duplicate_notifications_queue_one_job(client, owner):
    make_subscription(owner)
    for _ in range(3):
        assert client.post("/webhooks/graph", json=notification(STATE)).status_code == 202
    assert graph_jobs(owner) == 1


def test_worker_fetches_ingests_and_triages(client, owner):
    make_subscription(owner)
    client.post("/webhooks/graph", json=notification(STATE, "AAMk-42"))

    def fake_fetcher(mailbox_id):
        def fetch(message_id: str) -> FetchedMessage:
            return FetchedMessage(
                provider_message_id=message_id,
                from_address="billing@lonestarfreight.example",
                from_name="Dana Whitfield",
                subject="Has INV-0998 been paid?",
                body="Hi, has invoice INV-0998 been paid yet? Thanks, Dana",
                received_at=datetime.now(UTC),
                conversation_id="conv-1",
            )

        return fetch

    while process_one(RulesTriager(), fake_fetcher):
        pass

    row = owner.execute(
        text(
            "SELECT e.status, t.category, d.status AS draft_status, d.body FROM emails e "
            "JOIN triage_results t ON t.email_id = e.id JOIN drafts d ON d.email_id = e.id "
            "WHERE e.provider_message_id = 'AAMk-42'"
        )
    ).one()
    assert row.status == "triaged"
    assert row.category == "payment_status"
    assert row.draft_status == "pending"
    assert "ACH-" in row.body  # payment reference from our records


def test_failed_jobs_back_off_then_give_up(owner, monkeypatch):
    monkeypatch.setenv("JOB_MAX_ATTEMPTS", "2")
    from app.config import get_settings

    get_settings.cache_clear()

    class Broken(RulesTriager):
        def triage(self, email):
            raise RuntimeError("model crashed")

    assert process_one(Broken())
    job = owner.execute(
        text("SELECT status, attempts, run_after > now() AS later FROM jobs ORDER BY id LIMIT 1")
    ).one()
    assert (job.status, job.attempts, job.later) == ("queued", 1, True)

    owner.execute(text("UPDATE jobs SET run_after = now() WHERE id = 1"))
    owner.commit()
    assert process_one(Broken())
    status = owner.execute(text("SELECT status FROM jobs WHERE id = 1")).scalar()
    email_status = owner.execute(
        text(
            "SELECT e.status FROM emails e JOIN jobs j ON j.payload->>'email_id' = e.id::text "
            "WHERE j.id = 1"
        )
    ).scalar()
    assert status == "failed"
    assert email_status == "failed"
    get_settings.cache_clear()
