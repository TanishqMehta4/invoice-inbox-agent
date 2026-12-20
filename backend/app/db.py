"""Database engine and sessions.

Tenant isolation is enforced twice:
  1. every query in the app is written against a tenant-scoped session, and
  2. Postgres row-level security (see the initial migration) filters every tenant table by
     the `app.tenant_id` setting, so a forgotten WHERE clause returns nothing instead of
     another customer's data.

A session carries its tenant in `session.info["tenant_id"]`. At the start of every
transaction we copy it into the transaction-local setting `app.tenant_id`; Postgres clears
it again at commit/rollback, so a pooled connection can never leak one tenant's context
into another request.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True, future=True)


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@event.listens_for(Session, "after_begin")
def _apply_tenant_context(session: Session, transaction, connection) -> None:  # noqa: ANN001
    tenant_id = session.info.get("tenant_id")
    connection.execute(
        text("SELECT set_config('app.tenant_id', :tid, true)"),
        {"tid": str(tenant_id) if tenant_id else ""},
    )


def new_tenant_session(tenant_id: uuid.UUID) -> Session:
    session = get_sessionmaker()()
    session.info["tenant_id"] = tenant_id
    return session


def new_system_session() -> Session:
    """A session with NO tenant context. Tenant tables are invisible to it (RLS);
    it can only touch system tables: api_keys, jobs, graph_subscriptions."""
    return get_sessionmaker()()


@contextmanager
def tenant_session(tenant_id: uuid.UUID) -> Iterator[Session]:
    session = new_tenant_session(tenant_id)
    try:
        yield session
    finally:
        session.close()


@contextmanager
def system_session() -> Iterator[Session]:
    session = new_system_session()
    try:
        yield session
    finally:
        session.close()
