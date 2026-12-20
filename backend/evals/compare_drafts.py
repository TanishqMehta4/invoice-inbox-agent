"""Compare models on the demo inbox, end to end: triage, then the reply draft.

    python -m evals.compare_drafts --model rules \\
        --model ollama:qwen2.5:7b-instruct-q4_K_M --model openai:gpt-4.1-mini

run_eval scores triage on the labeled set; this shows what reviewers would actually get.
Each model runs the real pipeline (risk rules, facts, grounding checks, template fallback)
on the seeded demo emails, in a throwaway database (inbox_compare) on the Compose Postgres.

For each model it reports how many drafts the model wrote and how many fell back to a
template, with the reason, plus every draft side by side. Results are saved under
evals/results/. The OpenAI key is read from LLM_API_KEY: the environment, or the
project's .env file. It is only ever sent to api.openai.com.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

HERE = Path(__file__).parent
BACKEND = HERE.parent
DB = "inbox_compare"
ADMIN_URL = os.environ.get(
    "COMPARE_ADMIN_DB_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/postgres"
)
_admin = make_url(ADMIN_URL)
OWNER_URL = _admin.set(database=DB).render_as_string(hide_password=False)
APP_URL = _admin.set(database=DB, username="inbox_app", password="inbox_app").render_as_string(
    hide_password=False
)

# Settings are read once, so point the app at the throwaway database before importing it.
os.environ.update(DATABASE_URL=APP_URL, MIGRATION_DATABASE_URL=OWNER_URL, DEMO_MODE="true")

from app.config import Settings  # noqa: E402
from app.llm.client import OpenAICompatClient  # noqa: E402
from app.llm.triagers import LLMTriager, RulesTriager, Triager, TriageRun  # noqa: E402
from app.schemas import EmailInput  # noqa: E402

PROVIDERS = {
    "ollama": "http://localhost:11434/v1",
    "openai": "https://api.openai.com/v1",
}
TABLES = (
    "audit_log, jobs, demo_outbox, drafts, triage_results, emails, invoices, vendors, "
    "graph_subscriptions, mailboxes, api_keys, users, tenants"
)


def api_key() -> str:
    if os.environ.get("LLM_API_KEY"):
        return os.environ["LLM_API_KEY"]
    env = BACKEND.parent / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "LLM_API_KEY":
                return value.strip().strip("\"'")
    return ""


def build(spec: str) -> Triager:
    if spec == "rules":
        return RulesTriager()
    provider, _, model = spec.partition(":")
    if provider not in PROVIDERS or not model:
        raise SystemExit(f"--model {spec!r}: use rules, ollama:<model> or openai:<model>")
    key = api_key() if provider == "openai" else ""
    if provider == "openai" and not key:
        raise SystemExit("Set LLM_API_KEY in the project's .env (or the environment) first.")
    settings = Settings(
        llm_provider="openai_compat",
        llm_base_url=PROVIDERS[provider],
        llm_model=model,
        llm_api_key=key,
    )
    return LLMTriager(OpenAICompatClient(settings))


class Recorder:
    """Wraps a triager to keep what the model wrote and why a draft was rejected."""

    def __init__(self, inner: Triager):
        self.inner = inner
        self.name = inner.name
        self.subject = ""
        self.raw: dict[str, str | None] = {}
        self.draft_ms: list[int] = []
        self.warnings: dict[str, list[str]] = {}

    def triage(self, email: EmailInput) -> TriageRun:
        self.subject = email.subject
        return self.inner.triage(email)

    def write_draft(self, email: EmailInput, facts: dict, signature: str) -> str | None:
        started = time.perf_counter()
        try:
            out = self.inner.write_draft(email, facts, signature)
        finally:
            if not isinstance(self.inner, RulesTriager):
                self.draft_ms.append(int((time.perf_counter() - started) * 1000))
        self.raw[email.subject] = out
        return out


class _Warnings(logging.Handler):
    def __init__(self, recorder: Recorder):
        super().__init__(logging.WARNING)
        self.recorder = recorder

    def emit(self, record: logging.LogRecord) -> None:
        self.recorder.warnings.setdefault(self.recorder.subject, []).append(record.getMessage())


def create_database() -> None:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))
        c.execute(text(f"CREATE DATABASE {DB}"))
        c.execute(text((BACKEND.parent / "db/init/01-app-role.sql").read_text()))
    admin.dispose()

    from alembic.config import Config

    from alembic import command

    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["url"] = OWNER_URL
    command.upgrade(cfg, "head")


def drop_database() -> None:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))
    admin.dispose()


def run_model(spec: str) -> dict:
    from app.db import get_engine
    from app.seed import seed
    from app.worker import process_one

    owner = create_engine(OWNER_URL)
    with Session(owner) as s:
        s.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        s.commit()
        seed(s)

    recorder = Recorder(build(spec))
    handler = _Warnings(recorder)
    loggers = [logging.getLogger(n) for n in ("app.services.drafting", "app.llm.client")]
    for lg in loggers:
        lg.addHandler(handler)
    started = time.perf_counter()
    try:
        while process_one(recorder):
            pass
    finally:
        for lg in loggers:
            lg.removeHandler(handler)
    seconds = time.perf_counter() - started

    with owner.connect() as c:
        rows = (
            c.execute(
                text(
                    "SELECT t.slug AS tenant, e.subject, e.from_name, tr.category, tr.urgency, "
                    "tr.risk_level, tr.latency_ms AS triage_ms, d.source, d.template, d.flags, "
                    "d.body FROM emails e JOIN tenants t ON t.id = e.tenant_id "
                    "LEFT JOIN triage_results tr ON tr.email_id = e.id "
                    "LEFT JOIN drafts d ON d.email_id = e.id ORDER BY t.slug, e.subject"
                )
            )
            .mappings()
            .all()
        )
    owner.dispose()
    get_engine().dispose()

    emails = []
    for r in rows:
        flags = list(r["flags"] or [])
        if r["source"] is None:
            outcome = "no draft (job failed)"
        elif r["source"] == "llm":
            outcome = "model"
        elif "draft_grounding_failed" in flags:
            outcome = "fallback: failed checks"
        elif "llm_failed" in flags:
            outcome = "fallback: model error"
        else:
            outcome = f"template by policy ({r['template']})"
        emails.append(
            {
                **{k: r[k] for k in ("tenant", "subject", "category", "urgency", "risk_level")},
                "outcome": outcome,
                "body": r["body"],
                "model_wrote": recorder.raw.get(r["subject"]),
                "problems": recorder.warnings.get(r["subject"], []),
            }
        )
    eligible = [e for e in emails if not e["outcome"].startswith("template by policy")]
    triage_ms = [r["triage_ms"] for r in rows if r["triage_ms"] is not None]
    return {
        "model": spec,
        "emails": emails,
        "model_drafts": sum(e["outcome"] == "model" for e in eligible),
        "eligible": len(eligible),
        "fallbacks": sum(e["outcome"].startswith("fallback") for e in eligible),
        "failed_jobs": sum(e["outcome"].startswith("no draft") for e in emails),
        "median_triage_ms": int(statistics.median(triage_ms)) if triage_ms else None,
        "median_draft_ms": int(statistics.median(recorder.draft_ms)) if recorder.draft_ms else None,
        "seconds": round(seconds, 1),
    }


def report(results: list[dict]) -> str:
    lines = [
        f"## Drafts on the demo inbox ({len(results[0]['emails'])} emails)",
        "",
        "| model | drafts the model wrote | fell back to template | failed jobs "
        "| median triage | median draft | total |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        ms = lambda v: f"{v} ms" if v is not None else "-"  # noqa: E731
        lines.append(
            f"| {r['model']} | {r['model_drafts']} of {r['eligible']} | {r['fallbacks']} "
            f"| {r['failed_jobs']} | {ms(r['median_triage_ms'])} | {ms(r['median_draft_ms'])} "
            f"| {r['seconds']} s |"
        )
    lines += ["", "Emails that get a fixed template by policy (look-alike domain, bank change,"]
    lines += ["unverified sender) aren't counted: no model writes those."]
    subjects = [e["subject"] for e in results[0]["emails"]]
    for i, subject in enumerate(subjects):
        lines += ["", f"### {subject}"]
        for r in results:
            e = r["emails"][i]
            lines += [
                "",
                f"**{r['model']}**: {e['category']} / {e['urgency']} / risk {e['risk_level']}"
                f" -> {e['outcome']}",
            ]
            if e["outcome"].startswith("fallback") and e["model_wrote"]:
                lines += ["", f"Rejected model text: _{e['model_wrote']}_"]
                lines += [f"Why: {p}" for p in e["problems"]]
            lines += ["", "```", (e["body"] or "").strip(), "```"]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--model",
        action="append",
        required=True,
        help="rules, ollama:<model> or openai:<model>; repeat to compare",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)

    create_database()
    try:
        results = []
        for spec in args.model:
            print(f"Running {spec} ...", flush=True)
            results.append(run_model(spec))
    finally:
        drop_database()

    text_report = report(results)
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    stem = out_dir / f"{datetime.now(UTC):%Y%m%d-%H%M%S}-drafts"
    stem.with_suffix(".json").write_text(json.dumps(results, indent=2, default=str))
    stem.with_suffix(".md").write_text(text_report, encoding="utf-8")
    print(text_report.split("\n### ")[0])
    print(f"\nFull side-by-side: {stem.with_suffix('.md').relative_to(BACKEND)}")


if __name__ == "__main__":
    main()
