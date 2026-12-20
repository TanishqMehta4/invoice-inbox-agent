"""One company must never see, change or be told about another company's data."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.conftest import (
    ACME_KEY,
    APP_URL,
    GLOBEX_KEY,
    auth,
    draft_for_subject,
    drain,
    tenant_id,
)


def test_requests_need_a_valid_key(client):
    assert client.get("/api/emails").status_code == 401
    assert client.get("/api/emails", headers=auth("nope")).status_code == 401


def test_each_tenant_lists_only_its_own_emails(client):
    drain()
    acme = client.get("/api/emails?view=all", headers=auth(ACME_KEY)).json()
    globex = client.get("/api/emails?view=all", headers=auth(GLOBEX_KEY)).json()
    assert len(acme) == 9
    assert len(globex) == 2
    assert not {e["id"] for e in acme} & {e["id"] for e in globex}


def test_cannot_read_or_approve_another_tenants_email(client, owner):
    drain()
    globex_draft = draft_for_subject(owner, "PM-4471-B payment date")

    r = client.get(f"/api/emails/{globex_draft['email_id']}", headers=auth(ACME_KEY))
    assert r.status_code == 404

    r = client.post(f"/api/drafts/{globex_draft['id']}/approve", headers=auth(ACME_KEY))
    assert r.status_code == 404
    r = client.patch(
        f"/api/drafts/{globex_draft['id']}", json={"body": "hijacked"}, headers=auth(ACME_KEY)
    )
    assert r.status_code == 404

    owner.expire_all()
    after = draft_for_subject(owner, "PM-4471-B payment date")
    assert after["status"] == "pending"
    assert "hijacked" not in after["body"]
    assert owner.execute(text("SELECT count(*) FROM demo_outbox")).scalar() == 0


def test_same_invoice_number_resolves_to_each_tenants_own_record(client, owner):
    """Both companies have an INV-1042 from the same vendor, with different amounts."""
    drain()
    acme = draft_for_subject(owner, "Payment status for INV-1042 and INV-1057")["body"]
    globex = draft_for_subject(owner, "INV-1042 payment confirmation?")["body"]
    assert "$4,850.00" in acme and "$7,200.00" not in acme
    assert "$7,200.00" in globex and "$4,850.00" not in globex


def test_row_level_security_hides_everything_without_a_tenant(owner):
    """Even raw SQL as the app role sees nothing unless a tenant is set."""
    drain()
    acme_id = tenant_id(owner, "acme")
    engine = create_engine(APP_URL)
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM emails")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM invoices")).scalar() == 0
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(acme_id)})
        assert c.execute(text("SELECT count(*) FROM emails")).scalar() == 9
        assert c.execute(text("SELECT count(DISTINCT tenant_id) FROM invoices")).scalar() == 1
    engine.dispose()


def test_row_level_security_blocks_writing_into_another_tenant(owner):
    acme_id = tenant_id(owner, "acme")
    globex_id = tenant_id(owner, "globex")
    engine = create_engine(APP_URL)
    with engine.connect() as c, pytest.raises(ProgrammingError, match="row-level security"):
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(acme_id)})
        c.execute(
            text("INSERT INTO vendors (id, tenant_id, name) VALUES (:id, :t, 'sneaky')"),
            {"id": str(uuid.uuid4()), "t": str(globex_id)},
        )
    engine.dispose()


def test_audit_log_is_append_only_for_the_app(owner):
    drain()
    acme_id = tenant_id(owner, "acme")
    engine = create_engine(APP_URL)
    with engine.connect() as c, pytest.raises(ProgrammingError, match="permission denied"):
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(acme_id)})
        c.execute(text("DELETE FROM audit_log"))
    engine.dispose()
