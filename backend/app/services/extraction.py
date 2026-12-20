"""Deterministic extraction of invoice numbers and amounts from email text.

The LLM also returns invoice numbers; we take the union so a model miss doesn't hide a
match, and so the grounding check on drafts has something model-independent to trust.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

# "INV-1042", "inv 1042", "INV_20931A"
_INV_PREFIXED = re.compile(r"\bINV[-_ ]?\d{3,10}[A-Z]?\b", re.IGNORECASE)
# "invoice #88213", "Invoice No. 4471-B", "invoice number: 99120"
_INV_AFTER_WORD = re.compile(
    r"\binvoices?\s*(?:number|num|no\.?|nr\.?|#)?\s*[:#]?\s*(?P<id>[A-Z0-9][A-Z0-9-]{2,15})",
    re.IGNORECASE,
)
# "$1,250.00", "$ 980", "USD 4,000.50"
_AMOUNT = re.compile(
    r"(?:\$\s?|USD\s?)(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+(?:\.\d{2})?)",
    re.IGNORECASE,
)


def invoice_key(raw: str) -> str:
    """Normalize an invoice identifier so 'INV-1042', 'inv 1042' and 'Invoice #1042' match."""
    key = re.sub(r"[^A-Z0-9]", "", raw.upper())
    return re.sub(r"^(INVOICE|INV)", "", key) or key


def extract_invoice_numbers(text: str) -> list[str]:
    found: list[str] = []
    for m in _INV_PREFIXED.finditer(text):
        found.append(m.group(0).upper().replace("_", "-").replace(" ", "-"))
    for m in _INV_AFTER_WORD.finditer(text):
        token = m.group("id").rstrip("-")
        if any(c.isdigit() for c in token):
            found.append(token.upper())
    # de-duplicate by normalized key, keep first spelling
    seen: set[str] = set()
    out: list[str] = []
    for f in found:
        k = invoice_key(f)
        if k and k not in seen:
            seen.add(k)
            out.append(f)
    return out


def extract_amounts(text: str) -> list[Decimal]:
    out: list[Decimal] = []
    for m in _AMOUNT.finditer(text):
        try:
            out.append(Decimal(m.group("num").replace(",", "")))
        except InvalidOperation:
            continue
    return out


def email_domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().lower() if "@" in address else ""


def format_money(amount: Decimal, currency: str = "USD") -> str:
    if currency == "USD":
        return f"${amount:,.2f}"
    return f"{amount:,.2f} {currency}"
