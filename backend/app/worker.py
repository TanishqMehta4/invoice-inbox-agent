"""Background worker: a small job queue on Postgres.

Jobs are claimed with SELECT ... FOR UPDATE SKIP LOCKED, so any number of workers can
run side by side without taking the same job. A job left 'running' by a crashed worker is
picked up again after five minutes. Failures back off exponentially and give up after
JOB_MAX_ATTEMPTS. Each job runs inside a session scoped to the job's tenant.

    python -m app.worker
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
import uuid
from collections.abc import Callable

from sqlalchemy import text

from app.config import get_settings
from app.db import system_session, tenant_session
from app.llm.triagers import Triager, build_triager
from app.logging_setup import setup_logging
from app.mail.base import FetchedMessage
from app.models import Email, Mailbox
from app.services.pipeline import audit, ingest_email, triage_email

log = logging.getLogger("worker")

CLAIM_SQL = text(
    """
    UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_at = now()
    WHERE id = (
        SELECT id FROM jobs
        WHERE (status = 'queued' AND run_after <= now())
           OR (status = 'running' AND locked_at < now() - interval '5 minutes')
        ORDER BY id
        FOR UPDATE SKIP LOCKED
        LIMIT 1
    )
    RETURNING id, tenant_id, kind, payload, attempts
    """
)

Fetcher = Callable[[uuid.UUID], Callable[[str], FetchedMessage]]


def _graph_fetcher(mailbox_id: uuid.UUID) -> Callable[[str], FetchedMessage]:
    from app.mail.graph import GraphMailProvider

    return GraphMailProvider.from_settings().fetch_message


def run_job(
    tenant_id: uuid.UUID,
    kind: str,
    payload: dict,
    triager: Triager,
    fetcher: Fetcher = _graph_fetcher,
) -> None:
    with tenant_session(tenant_id) as s:
        if kind == "triage_email":
            triage_email(s, uuid.UUID(payload["email_id"]), triager)
        elif kind == "fetch_graph_message":
            mailbox = s.get(Mailbox, uuid.UUID(payload["mailbox_id"]))
            if mailbox is None:
                raise LookupError("mailbox not found")
            msg = fetcher(mailbox.id)(payload["message_id"])
            if msg.from_address == mailbox.address:
                return  # our own message; nothing to triage
            ingest_email(
                s,
                tenant_id=tenant_id,
                mailbox_id=mailbox.id,
                provider_message_id=msg.provider_message_id,
                from_address=msg.from_address,
                from_name=msg.from_name,
                subject=msg.subject,
                body=msg.body,
                received_at=msg.received_at,
                conversation_id=msg.conversation_id,
            )
            s.commit()
        else:
            raise ValueError(f"unknown job kind {kind}")


def process_one(triager: Triager, fetcher: Fetcher = _graph_fetcher) -> bool:
    """Claim and run one job. Returns False when the queue is empty."""
    settings = get_settings()
    with system_session() as s:
        job = s.execute(CLAIM_SQL).first()
        s.commit()
    if job is None:
        return False

    try:
        run_job(job.tenant_id, job.kind, job.payload, triager, fetcher)
    except Exception as exc:  # noqa: BLE001 - the queue records every failure
        give_up = job.attempts >= settings.job_max_attempts
        log.exception("Job %s (%s) failed on attempt %s", job.id, job.kind, job.attempts)
        with system_session() as s:
            s.execute(
                text(
                    "UPDATE jobs SET status = :status, last_error = :err, locked_at = NULL, "
                    "run_after = now() + make_interval(secs => :delay) WHERE id = :id"
                ),
                {
                    "status": "failed" if give_up else "queued",
                    "err": str(exc)[:1000],
                    "delay": 2**job.attempts,
                    "id": job.id,
                },
            )
            s.commit()
        if give_up and job.kind == "triage_email":
            with tenant_session(job.tenant_id) as ts:
                email = ts.get(Email, uuid.UUID(job.payload["email_id"]))
                if email is not None:
                    email.status = "failed"
                    audit(
                        ts,
                        job.tenant_id,
                        "system",
                        "triage_failed",
                        "email",
                        email.id,
                        error=str(exc)[:500],
                    )
                    ts.commit()
        return True

    with system_session() as s:
        s.execute(
            text("UPDATE jobs SET status = 'done', locked_at = NULL WHERE id = :id"), {"id": job.id}
        )
        s.commit()
    return True


def _serve_health(port: int) -> None:
    """Platforms such as Cloud Run expect a container to listen on $PORT."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Health(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def main() -> None:
    settings = get_settings()
    if os.environ.get("PORT"):
        _serve_health(int(os.environ["PORT"]))
    setup_logging(settings.log_level)
    triager = build_triager(settings)
    log.info("Worker started (triager=%s)", triager.name)

    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while not stopping:
        try:
            worked = process_one(triager)
        except Exception:  # noqa: BLE001 - e.g. database restarting; keep the loop alive
            log.exception("Worker loop error")
            worked = False
        if not worked:
            time.sleep(settings.worker_poll_interval_s)
    log.info("Worker stopped")


if __name__ == "__main__":
    main()
