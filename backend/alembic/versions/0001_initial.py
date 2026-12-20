"""Initial schema, row-level security and grants.

Revision ID: 0001
Create Date: 2026-12-19
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

APP_ROLE = "inbox_app"

# Tables that hold a tenant's data. Each gets a row-level security policy.
TENANT_TABLES = [
    "users",
    "mailboxes",
    "vendors",
    "invoices",
    "emails",
    "triage_results",
    "drafts",
    "demo_outbox",
    "audit_log",
]

# NULLIF matters: once a transaction-local setting has been used on a connection,
# current_setting() returns '' (not NULL) when it is unset, and ''::uuid would raise.
CURRENT_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"

SCHEMA = """
CREATE TABLE tenants (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,
    slug        text NOT NULL UNIQUE,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid NOT NULL REFERENCES tenants(id),
    email         text NOT NULL,
    display_name  text NOT NULL,
    role          text NOT NULL DEFAULT 'reviewer' CHECK (role IN ('reviewer', 'admin')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, email)
);

CREATE TABLE api_keys (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    user_id     uuid NOT NULL REFERENCES users(id),
    key_hash    text NOT NULL UNIQUE,
    label       text NOT NULL DEFAULT '',
    created_at  timestamptz NOT NULL DEFAULT now(),
    revoked_at  timestamptz
);

CREATE TABLE mailboxes (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    provider    text NOT NULL CHECK (provider IN ('demo', 'graph')),
    address     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, address)
);

CREATE TABLE graph_subscriptions (
    id                 text PRIMARY KEY,
    tenant_id          uuid NOT NULL REFERENCES tenants(id),
    mailbox_id         uuid NOT NULL REFERENCES mailboxes(id),
    client_state_hash  text NOT NULL,
    expires_at         timestamptz NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE vendors (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           uuid NOT NULL REFERENCES tenants(id),
    name                text NOT NULL,
    email_domains       text[] NOT NULL DEFAULT '{}',
    payment_terms_days  integer NOT NULL DEFAULT 30,
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE invoices (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id               uuid NOT NULL REFERENCES tenants(id),
    vendor_id               uuid NOT NULL REFERENCES vendors(id),
    invoice_number          text NOT NULL,
    invoice_key             text NOT NULL,
    po_number               text,
    amount                  numeric(12, 2) NOT NULL CHECK (amount >= 0),
    currency                text NOT NULL DEFAULT 'USD',
    status                  text NOT NULL CHECK (status IN ('received', 'approved',
                              'scheduled', 'paid', 'disputed', 'rejected')),
    invoice_date            date NOT NULL,
    due_date                date NOT NULL,
    scheduled_payment_date  date,
    paid_at                 date,
    payment_reference       text,
    created_at              timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, vendor_id, invoice_key),
    CHECK (status <> 'paid' OR paid_at IS NOT NULL),
    CHECK (status <> 'scheduled' OR scheduled_payment_date IS NOT NULL)
);
CREATE INDEX invoices_tenant_key_idx ON invoices (tenant_id, invoice_key);

CREATE TABLE emails (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id            uuid NOT NULL REFERENCES tenants(id),
    mailbox_id           uuid NOT NULL REFERENCES mailboxes(id),
    provider_message_id  text NOT NULL,
    conversation_id      text,
    from_address         text NOT NULL,
    from_name            text NOT NULL DEFAULT '',
    subject              text NOT NULL DEFAULT '',
    body_text            text NOT NULL DEFAULT '',
    received_at          timestamptz NOT NULL,
    status               text NOT NULL DEFAULT 'received'
                           CHECK (status IN ('received', 'triaged', 'failed')),
    created_at           timestamptz NOT NULL DEFAULT now(),
    -- the same message can never be ingested twice (webhooks are delivered at least once)
    UNIQUE (tenant_id, mailbox_id, provider_message_id)
);
CREATE INDEX emails_tenant_received_idx ON emails (tenant_id, received_at DESC);

CREATE TABLE triage_results (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid NOT NULL REFERENCES tenants(id),
    email_id          uuid NOT NULL UNIQUE REFERENCES emails(id),
    category          text NOT NULL CHECK (category IN ('payment_status', 'invoice_submission',
                        'remittance_request', 'dispute', 'bank_details_change', 'other')),
    urgency           text NOT NULL CHECK (urgency IN ('low', 'medium', 'high')),
    summary           text NOT NULL,
    requested_action  text NOT NULL DEFAULT '',
    invoice_numbers   text[] NOT NULL DEFAULT '{}',
    vendor_id         uuid REFERENCES vendors(id),
    sender_verified   boolean NOT NULL DEFAULT false,
    risk_level        text NOT NULL DEFAULT 'low'
                        CHECK (risk_level IN ('low', 'medium', 'high')),
    risk_flags        text[] NOT NULL DEFAULT '{}',
    model             text NOT NULL,
    prompt_version    text NOT NULL,
    latency_ms        integer NOT NULL DEFAULT 0,
    raw_output        jsonb,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE drafts (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          uuid NOT NULL REFERENCES tenants(id),
    email_id           uuid NOT NULL REFERENCES emails(id),
    status             text NOT NULL DEFAULT 'pending' CHECK (status IN
                         ('pending', 'sending', 'sent', 'send_failed', 'rejected')),
    body               text NOT NULL,
    original_body      text NOT NULL,
    source             text NOT NULL CHECK (source IN ('llm', 'template')),
    template           text,
    flags              text[] NOT NULL DEFAULT '{}',
    reviewed_by        uuid REFERENCES users(id),
    reviewed_at        timestamptz,
    reject_reason      text,
    provider_draft_id  text,
    provider_sent_id   text,
    sent_at            timestamptz,
    last_error         text,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    -- A draft can only leave 'pending' because a person reviewed it.
    CHECK (status = 'pending' OR reviewed_by IS NOT NULL),
    CHECK (status <> 'sent' OR sent_at IS NOT NULL)
);
-- At most one live draft per email.
CREATE UNIQUE INDEX drafts_one_open_per_email
    ON drafts (email_id) WHERE status IN ('pending', 'sending', 'send_failed');

CREATE TABLE demo_outbox (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    draft_id    uuid NOT NULL UNIQUE REFERENCES drafts(id),
    to_address  text NOT NULL,
    subject     text NOT NULL,
    body        text NOT NULL,
    sent_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE jobs (
    id          bigserial PRIMARY KEY,
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    kind        text NOT NULL,
    payload     jsonb NOT NULL,
    dedupe_key  text NOT NULL UNIQUE,
    status      text NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts    integer NOT NULL DEFAULT 0,
    run_after   timestamptz NOT NULL DEFAULT now(),
    locked_at   timestamptz,
    last_error  text,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_ready_idx ON jobs (run_after) WHERE status = 'queued';

CREATE TABLE audit_log (
    id          bigserial PRIMARY KEY,
    tenant_id   uuid NOT NULL REFERENCES tenants(id),
    actor       text NOT NULL,
    action      text NOT NULL,
    entity      text NOT NULL,
    entity_id   text NOT NULL,
    details     jsonb NOT NULL DEFAULT '{}',
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_entity_idx ON audit_log (tenant_id, entity, entity_id);
"""


def upgrade() -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                RAISE EXCEPTION
                    'Role {APP_ROLE} does not exist. Run db/init/01-app-role.sql first.';
            END IF;
        END $$;
        """
    )
    op.execute(SCHEMA)

    # Row-level security: a tenant table only shows rows for the current tenant, and
    # refuses inserts/updates that would write another tenant's id.
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON tenants "
        f"USING (id = {CURRENT_TENANT}) WITH CHECK (id = {CURRENT_TENANT})"
    )
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING (tenant_id = {CURRENT_TENANT}) WITH CHECK (tenant_id = {CURRENT_TENANT})"
        )

    # The app role gets data access only: no DDL, no RLS bypass, and the audit log is
    # append-only from the app's point of view.
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    op.execute(f"REVOKE UPDATE, DELETE ON audit_log FROM {APP_ROLE}")
    op.execute(f"REVOKE INSERT, UPDATE, DELETE ON tenants FROM {APP_ROLE}")


def downgrade() -> None:
    for table in [
        "audit_log",
        "jobs",
        "demo_outbox",
        "drafts",
        "triage_results",
        "emails",
        "invoices",
        "vendors",
        "graph_subscriptions",
        "mailboxes",
        "api_keys",
        "users",
        "tenants",
    ]:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
