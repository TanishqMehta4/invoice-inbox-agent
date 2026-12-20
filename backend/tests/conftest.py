"""Tests run against a real Postgres (row-level security can't be faked), in a throwaway
database called inbox_test. The app connects as the restricted inbox_app role, exactly as
in production; setup and assertions about raw state use the owner connection.

Environment (defaults suit `docker compose up db`):
  TEST_ADMIN_DB_URL  owner/superuser URL to the server's `postgres` database
  TEST_APP_DB_URL    inbox_app URL to the inbox_test database
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

BACKEND = Path(__file__).resolve().parents[1]
ADMIN_URL = os.environ.get(
    "TEST_ADMIN_DB_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/postgres"
)
APP_URL = os.environ.get(
    "TEST_APP_DB_URL", "postgresql+psycopg://inbox_app:inbox_app@localhost:5432/inbox_test"
)
OWNER_URL = make_url(ADMIN_URL).set(database="inbox_test").render_as_string(hide_password=False)

os.environ.update(
    DATABASE_URL=APP_URL,
    MIGRATION_DATABASE_URL=OWNER_URL,
    LLM_PROVIDER="rules",
    DEMO_MODE="true",
    LOG_LEVEL="WARNING",
)

TABLES = (
    "audit_log, jobs, demo_outbox, drafts, triage_results, emails, invoices, vendors, "
    "graph_subscriptions, mailboxes, api_keys, users, tenants"
)

ACME_KEY = "demo-key-acme-maria"
GLOBEX_KEY = "demo-key-globex-sam"


@pytest.fixture(scope="session", autouse=True)
def database() -> None:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS inbox_test WITH (FORCE)"))
        c.execute(text("CREATE DATABASE inbox_test"))
        c.execute(text((BACKEND.parent / "db/init/01-app-role.sql").read_text()))
    admin.dispose()

    from alembic.config import Config

    from alembic import command

    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["url"] = OWNER_URL
    command.upgrade(cfg, "head")

    from app.config import get_settings
    from app.db import get_engine, get_sessionmaker

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()


@pytest.fixture
def owner() -> Session:
    engine = create_engine(OWNER_URL)
    with Session(engine) as s:
        yield s
    engine.dispose()


@pytest.fixture(autouse=True)
def seeded(owner: Session) -> None:
    """Every test starts from the seeded demo data, before triage."""
    owner.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    owner.commit()
    from app.seed import seed

    seed(owner)
    owner.expunge_all()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import create_app

    return TestClient(create_app())


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def drain(triager=None) -> int:
    """Run the worker until the queue is empty."""
    from app.llm.triagers import RulesTriager
    from app.worker import process_one

    triager = triager or RulesTriager()
    n = 0
    while process_one(triager):
        n += 1
    return n


def tenant_id(owner: Session, slug: str) -> uuid.UUID:
    return owner.execute(text("SELECT id FROM tenants WHERE slug = :s"), {"s": slug}).scalar_one()


def draft_for_subject(owner: Session, subject: str) -> dict:
    row = (
        owner.execute(
            text(
                "SELECT d.* FROM drafts d JOIN emails e ON e.id = d.email_id WHERE e.subject = :s"
            ),
            {"s": subject},
        )
        .mappings()
        .one()
    )
    return dict(row)
