"""API-key authentication. Each key belongs to one user in one tenant; the tenant on the
key is the only source of tenant context for a request (never a header or a parameter
the caller can choose)."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import new_tenant_session, system_session, tenant_session
from app.models import ApiKey, User


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    display_name: str


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def generate_api_key() -> str:
    return f"iia_{secrets.token_urlsafe(32)}"


def get_principal(authorization: str | None = Header(default=None)) -> Principal:
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Missing or invalid API key",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not authorization or not authorization.lower().startswith("bearer "):
        raise unauthorized
    key = authorization.split(" ", 1)[1].strip()
    with system_session() as s:
        row = s.execute(
            select(ApiKey.tenant_id, ApiKey.user_id).where(
                ApiKey.key_hash == hash_api_key(key), ApiKey.revoked_at.is_(None)
            )
        ).first()
    if row is None:
        raise unauthorized
    with tenant_session(row.tenant_id) as s:
        user = s.get(User, row.user_id)
        if user is None:
            raise unauthorized
        return Principal(user.id, user.tenant_id, user.email, user.display_name)


def get_db(principal: Principal = Depends(get_principal)) -> Iterator[Session]:
    session = new_tenant_session(principal.tenant_id)
    try:
        yield session
    finally:
        session.close()
