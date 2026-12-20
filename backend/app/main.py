from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api import drafts, emails, webhooks
from app.config import get_settings
from app.db import system_session
from app.logging_setup import setup_logging
from app.seed import DEMO_ACCOUNTS


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)
    app = FastAPI(
        title="Invoice Inbox Agent",
        description="Triage an accounts-payable inbox with an LLM. "
        "A person approves every reply before it is sent.",
        version="0.1.0",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(emails.router)
    app.include_router(drafts.router)
    app.include_router(webhooks.router)

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    def readyz() -> dict:
        with system_session() as s:
            s.execute(text("SELECT 1"))
        return {"status": "ready"}

    @app.get("/api/demo/accounts", tags=["demo"])
    def demo_accounts() -> list[dict]:
        """Demo sign-in shortcuts. Only exists when DEMO_MODE is on."""
        if not get_settings().demo_mode:
            raise HTTPException(404, "Not found")
        return [
            {"tenant": a["tenant_name"], "user": a["display_name"], "api_key": a["api_key"]}
            for a in DEMO_ACCOUNTS
        ]

    return app


app = create_app()
