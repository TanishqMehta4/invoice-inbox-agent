"""Score a triager on the labeled email set.

    python -m evals.run_eval                       # keyword baseline
    LLM_PROVIDER=openai_compat LLM_MODEL=qwen2.5:7b python -m evals.run_eval
    python -m evals.run_eval --check               # CI: fail if a safety rule regresses

Reports category and urgency accuracy, invoice-number extraction, and recall of
bank-change requests (the model's category AND the deterministic rule, since the rule is
what actually protects us). Results are saved under evals/results/ so runs with different
models or prompts can be compared.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from app.config import get_settings
from app.llm.client import LLMError
from app.llm.triagers import build_triager
from app.schemas import EmailInput
from app.services.extraction import extract_invoice_numbers, invoice_key
from app.services.risk import is_bank_change_request

HERE = Path(__file__).parent


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def evaluate(rows: list[dict]) -> dict:
    triager = build_triager(get_settings())
    results = []
    for row in rows:
        email = EmailInput(**{k: row[k] for k in ("from_address", "from_name", "subject", "body")})
        exp = row["expected"]
        started = time.perf_counter()
        try:
            out = triager.triage(email).output
            error = None
        except LLMError as exc:
            out, error = None, str(exc)
        ms = int((time.perf_counter() - started) * 1000)
        text = f"{row['subject']}\n{row['body']}"
        found = {invoice_key(n) for n in (out.invoice_numbers if out else [])}
        found |= {invoice_key(n) for n in extract_invoice_numbers(text)}
        results.append(
            {
                "id": row["id"],
                "subject": row["subject"],
                "expected": exp,
                "got": out.model_dump() if out else None,
                "error": error,
                "latency_ms": ms,
                "category_ok": bool(out) and out.category == exp["category"],
                "urgency_ok": bool(out) and out.urgency == exp["urgency"],
                "invoices_ok": found == {invoice_key(n) for n in exp["invoice_numbers"]},
                "rule_bank_change": is_bank_change_request(row["subject"], row["body"]),
            }
        )

    n = len(results)
    bank = [r for r in results if r["expected"]["bank_change"]]
    not_bank = [r for r in results if not r["expected"]["bank_change"]]
    return {
        "model": triager.name,
        "run_at": datetime.now(UTC).isoformat(),
        "n": n,
        "category_accuracy": sum(r["category_ok"] for r in results) / n,
        "urgency_accuracy": sum(r["urgency_ok"] for r in results) / n,
        "invoice_extraction_accuracy": sum(r["invoices_ok"] for r in results) / n,
        "model_bank_change_recall": sum(
            1 for r in bank if r["got"] and r["got"]["category"] == "bank_details_change"
        )
        / max(len(bank), 1),
        "rule_bank_change_recall": sum(r["rule_bank_change"] for r in bank) / max(len(bank), 1),
        "rule_bank_change_false_positives": sum(r["rule_bank_change"] for r in not_bank),
        "errors": sum(1 for r in results if r["error"]),
        "median_latency_ms": sorted(r["latency_ms"] for r in results)[n // 2],
        "confusions": Counter(
            f"{r['expected']['category']} -> {r['got']['category'] if r['got'] else 'ERROR'}"
            for r in results
            if not r["category_ok"]
        ),
        "results": results,
    }


def report(summary: dict) -> str:
    pct = lambda x: f"{x:.0%}"  # noqa: E731
    lines = [
        f"## Eval: {summary['model']} on {summary['n']} emails",
        "",
        "| metric | value |",
        "|---|---|",
        f"| category accuracy | {pct(summary['category_accuracy'])} |",
        f"| urgency accuracy | {pct(summary['urgency_accuracy'])} |",
        f"| invoice numbers (model + regex) | {pct(summary['invoice_extraction_accuracy'])} |",
        f"| bank-change recall, model category | {pct(summary['model_bank_change_recall'])} |",
        f"| bank-change recall, safety rule | {pct(summary['rule_bank_change_recall'])} |",
        f"| safety rule false positives | {summary['rule_bank_change_false_positives']} |",
        f"| model errors | {summary['errors']} |",
        f"| median latency | {summary['median_latency_ms']} ms |",
    ]
    if summary["confusions"]:
        lines += ["", "Misclassified (expected -> got):"]
        lines += [f"- {k} x{v}" for k, v in summary["confusions"].most_common()]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=HERE / "dataset.jsonl")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero if the bank-change safety rule misses anything",
    )
    parser.add_argument("--min-category-accuracy", type=float, default=0.0)
    args = parser.parse_args()

    summary = evaluate(load(args.dataset))
    print(report(summary))

    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    safe = summary["model"].replace("/", "_").replace(":", "_")
    path = out_dir / f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{safe}.json"
    path.write_text(json.dumps({**summary, "confusions": dict(summary["confusions"])}, indent=2))
    print(f"\nSaved {path.relative_to(HERE.parent)}")

    if args.check:
        failures = []
        if summary["rule_bank_change_recall"] < 1.0:
            failures.append("bank-change safety rule missed a request")
        if summary["category_accuracy"] < args.min_category_accuracy:
            failures.append(f"category accuracy below {args.min_category_accuracy:.0%}")
        if failures:
            print("\nCHECK FAILED: " + "; ".join(failures))
            sys.exit(1)
        print("\nChecks passed.")


if __name__ == "__main__":
    main()
