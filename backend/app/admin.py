"""Admin commands (run as the table owner).

    python -m app.admin create-tenant --name "Acme Logistics" --slug acme \\
        --user-email you@example.com --user-name "Your Name"
    python -m app.admin create-key --tenant acme --user-email you@example.com
    python -m app.admin add-vendor --tenant acme --name "Test Vendor" --domain example.org
    python -m app.admin add-invoice --tenant acme --vendor "Test Vendor" --number INV-500 \\
        --amount 1200.00 --status scheduled --due 2027-01-15 --scheduled 2027-01-10

API keys are shown once and only their SHA-256 hash is stored.
"""

from __future__ import annotations

import argparse
import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.auth import generate_api_key, hash_api_key
from app.config import get_settings
from app.models import ApiKey, Invoice, Mailbox, Tenant, User, Vendor
from app.services.extraction import invoice_key


def _session() -> Session:
    return Session(create_engine(get_settings().migration_database_url))


def create_tenant(name: str, slug: str, user_email: str, user_name: str) -> None:
    with _session() as s:
        tenant = Tenant(id=uuid.uuid4(), name=name, slug=slug)
        s.add(tenant)
        s.flush()
        user = User(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            email=user_email.lower(),
            display_name=user_name,
            role="admin",
        )
        s.add(user)
        s.add(Mailbox(tenant_id=tenant.id, provider="demo", address=f"ap@{slug}.example"))
        s.flush()
        key = generate_api_key()
        s.add(ApiKey(tenant_id=tenant.id, user_id=user.id, key_hash=hash_api_key(key)))
        s.commit()
    print(f"Created tenant {slug}. API key for {user_email} (shown once):\n{key}")


def create_key(slug: str, user_email: str) -> None:
    with _session() as s:
        tenant = s.execute(select(Tenant).where(Tenant.slug == slug)).scalar_one()
        user = s.execute(
            select(User).where(User.tenant_id == tenant.id, User.email == user_email.lower())
        ).scalar_one()
        key = generate_api_key()
        s.add(ApiKey(tenant_id=tenant.id, user_id=user.id, key_hash=hash_api_key(key)))
        s.commit()
    print(f"New API key for {user_email} (shown once):\n{key}")


def _tenant(s: Session, slug: str) -> Tenant:
    return s.execute(select(Tenant).where(Tenant.slug == slug)).scalar_one()


def add_vendor(slug: str, name: str, domains: list[str], terms: int) -> None:
    with _session() as s:
        tenant = _tenant(s, slug)
        s.add(
            Vendor(
                tenant_id=tenant.id,
                name=name,
                payment_terms_days=terms,
                email_domains=[d.lower() for d in domains],
            )
        )
        s.commit()
    print(f"Added vendor {name} ({', '.join(domains)}) to {slug}")


def add_invoice(
    slug: str,
    vendor_name: str,
    number: str,
    amount: str,
    status: str,
    due: str,
    scheduled: str | None,
    paid: str | None,
    reference: str | None,
) -> None:
    with _session() as s:
        tenant = _tenant(s, slug)
        vendor = s.execute(
            select(Vendor).where(Vendor.tenant_id == tenant.id, Vendor.name == vendor_name)
        ).scalar_one()
        s.add(
            Invoice(
                tenant_id=tenant.id,
                vendor_id=vendor.id,
                invoice_number=number,
                invoice_key=invoice_key(number),
                amount=Decimal(amount),
                status=status,
                invoice_date=date.today(),
                due_date=date.fromisoformat(due),
                scheduled_payment_date=date.fromisoformat(scheduled) if scheduled else None,
                paid_at=date.fromisoformat(paid) if paid else None,
                payment_reference=reference,
            )
        )
        s.commit()
    print(f"Added invoice {number} for {vendor_name} to {slug}")


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("create-tenant")
    t.add_argument("--name", required=True)
    t.add_argument("--slug", required=True)
    t.add_argument("--user-email", required=True)
    t.add_argument("--user-name", required=True)
    k = sub.add_parser("create-key")
    k.add_argument("--tenant", required=True)
    k.add_argument("--user-email", required=True)
    v = sub.add_parser("add-vendor")
    v.add_argument("--tenant", required=True)
    v.add_argument("--name", required=True)
    v.add_argument("--domain", action="append", required=True, help="repeat for more domains")
    v.add_argument("--terms-days", type=int, default=30)
    i = sub.add_parser("add-invoice")
    i.add_argument("--tenant", required=True)
    i.add_argument("--vendor", required=True)
    i.add_argument("--number", required=True)
    i.add_argument("--amount", required=True)
    i.add_argument(
        "--status",
        required=True,
        choices=["received", "approved", "scheduled", "paid", "disputed", "rejected"],
    )
    i.add_argument("--due", required=True, help="YYYY-MM-DD")
    i.add_argument("--scheduled", help="YYYY-MM-DD, required for status scheduled")
    i.add_argument("--paid", help="YYYY-MM-DD, required for status paid")
    i.add_argument("--reference")
    a = p.parse_args()
    if a.cmd == "create-tenant":
        create_tenant(a.name, a.slug, a.user_email, a.user_name)
    elif a.cmd == "create-key":
        create_key(a.tenant, a.user_email)
    elif a.cmd == "add-vendor":
        add_vendor(a.tenant, a.name, a.domain, a.terms_days)
    else:
        add_invoice(
            a.tenant,
            a.vendor,
            a.number,
            a.amount,
            a.status,
            a.due,
            a.scheduled,
            a.paid,
            a.reference,
        )


if __name__ == "__main__":
    main()
