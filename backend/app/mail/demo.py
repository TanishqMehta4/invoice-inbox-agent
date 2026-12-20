"""Demo provider: 'sends' a reply by writing it to the demo_outbox table, so the whole
flow can be tried without a real mailbox."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import DemoOutbox, Draft, Email


class DemoMailProvider:
    def __init__(self, session: Session):
        self.session = session

    def prepare_reply(self, email: Email, draft: Draft) -> str:
        return f"demo-draft-{draft.id}"

    def send_prepared(self, email: Email, draft: Draft) -> str:
        subject = email.subject
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"
        # draft_id is UNIQUE in demo_outbox: sending the same draft twice is a no-op.
        self.session.execute(
            insert(DemoOutbox)
            .values(
                tenant_id=draft.tenant_id,
                draft_id=draft.id,
                to_address=email.from_address,
                subject=subject,
                body=draft.body,
            )
            .on_conflict_do_nothing(index_elements=["draft_id"])
        )
        sent_id = self.session.execute(
            select(DemoOutbox.id).where(DemoOutbox.draft_id == draft.id)
        ).scalar_one()
        return str(sent_id)
