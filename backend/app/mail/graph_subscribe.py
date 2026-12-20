"""Create or renew the Graph webhook subscription for an Outlook inbox.

    python -m app.mail.graph_subscribe create --tenant acme --mailbox you@outlook.com \\
        --notification-url https://<your-tunnel>/webhooks/graph
    python -m app.mail.graph_subscribe renew

Every subscription gets a random clientState. Only its SHA-256 hash is stored; the webhook
rejects notifications whose clientState doesn't match.
"""

from __future__ import annotations

import argparse
import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.mail.graph import GraphMailProvider
from app.models import GraphSubscription, Mailbox, Tenant

# Outlook message subscriptions can last at most 4230 minutes; renew before then.
LIFETIME = timedelta(minutes=4200)


def _admin_session() -> Session:
    return Session(create_engine(get_settings().migration_database_url))


def create(tenant_slug: str, mailbox_address: str, notification_url: str) -> None:
    provider = GraphMailProvider.from_settings()
    with _admin_session() as s:
        tenant = s.execute(select(Tenant).where(Tenant.slug == tenant_slug)).scalar_one()
        mailbox = s.execute(
            select(Mailbox).where(
                Mailbox.tenant_id == tenant.id, Mailbox.address == mailbox_address.lower()
            )
        ).scalar_one_or_none()
        if mailbox is None:
            mailbox = Mailbox(
                tenant_id=tenant.id, provider="graph", address=mailbox_address.lower()
            )
            s.add(mailbox)
            s.flush()

        client_state = secrets.token_urlsafe(32)
        expires = datetime.now(UTC) + LIFETIME
        resp = provider._request(
            "POST",
            "/subscriptions",
            retry=False,
            json={
                "changeType": "created",
                "notificationUrl": notification_url,
                "resource": "me/mailFolders('Inbox')/messages",
                "expirationDateTime": expires.isoformat().replace("+00:00", "Z"),
                "clientState": client_state,
            },
        )
        if resp.status_code != 201:
            raise SystemExit(f"Subscription failed: HTTP {resp.status_code} {resp.text}")
        sub = resp.json()
        s.add(
            GraphSubscription(
                id=sub["id"],
                tenant_id=tenant.id,
                mailbox_id=mailbox.id,
                client_state_hash=hashlib.sha256(client_state.encode()).hexdigest(),
                expires_at=expires,
            )
        )
        s.commit()
        print(f"Subscribed {mailbox.address} for tenant {tenant.slug}; expires {expires:%c} UTC")


def renew() -> None:
    provider = GraphMailProvider.from_settings()
    with _admin_session() as s:
        for sub in s.execute(select(GraphSubscription)).scalars():
            expires = datetime.now(UTC) + LIFETIME
            resp = provider._request(
                "PATCH",
                f"/subscriptions/{sub.id}",
                retry=True,
                json={"expirationDateTime": expires.isoformat().replace("+00:00", "Z")},
            )
            if resp.status_code == 200:
                sub.expires_at = expires
                print(f"Renewed {sub.id} until {expires:%c} UTC")
            else:
                print(f"Could not renew {sub.id}: HTTP {resp.status_code} {resp.text[:200]}")
        s.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--tenant", required=True)
    c.add_argument("--mailbox", required=True)
    c.add_argument("--notification-url", required=True)
    sub.add_parser("renew")
    args = parser.parse_args()
    if args.cmd == "create":
        create(args.tenant, args.mailbox, args.notification_url)
    else:
        renew()


if __name__ == "__main__":
    main()
