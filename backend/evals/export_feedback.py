"""Export reviewed drafts as JSONL: the email, what the agent drafted, and what the
reviewer actually sent (or why they rejected it). Edited and rejected drafts are the most
useful examples for improving prompts, building eval cases or fine-tuning.

    python -m evals.export_feedback --out feedback.jsonl [--tenant acme]

Runs as the table owner, so it can export across tenants; handle the output as customer
data.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from app.config import get_settings

QUERY = """
SELECT t.slug AS tenant, e.from_address, e.subject, e.body_text, tr.category, tr.urgency,
       tr.risk_flags, tr.model, tr.prompt_version, d.source, d.template,
       d.original_body, d.body AS final_body, d.status, d.reject_reason,
       d.body <> d.original_body AS edited, d.reviewed_at
FROM drafts d
JOIN emails e ON e.id = d.email_id
JOIN tenants t ON t.id = d.tenant_id
JOIN triage_results tr ON tr.email_id = e.id
WHERE d.status IN ('sent', 'rejected') AND (CAST(:tenant AS text) IS NULL OR t.slug = :tenant)
ORDER BY d.reviewed_at
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tenant")
    args = parser.parse_args()
    engine = create_engine(get_settings().migration_database_url)
    with engine.connect() as c, args.out.open("w") as f:
        rows = c.execute(text(QUERY), {"tenant": args.tenant}).mappings().all()
        for row in rows:
            f.write(json.dumps(dict(row), default=str) + "\n")
    edited = sum(1 for r in rows if r["edited"])
    rejected = sum(1 for r in rows if r["status"] == "rejected")
    print(f"Wrote {len(rows)} reviewed drafts ({edited} edited, {rejected} rejected) to {args.out}")


if __name__ == "__main__":
    main()
