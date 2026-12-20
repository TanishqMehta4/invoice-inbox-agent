"""The mail provider interface.

Sending is split into two steps so a retry can never create a second message:
  prepare_reply() creates the reply once and returns its id, which we store;
  send_prepared() sends that stored reply. Retrying re-sends the same object, and
  providers refuse to send an already-sent one.
Only app.services.approvals calls send_prepared(), and only for a draft a person approved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.models import Draft, Email


class SendError(RuntimeError):
    pass


@dataclass
class FetchedMessage:
    provider_message_id: str
    from_address: str
    from_name: str
    subject: str
    body: str
    received_at: datetime
    conversation_id: str | None


class MailProvider(Protocol):
    def prepare_reply(self, email: Email, draft: Draft) -> str: ...

    def send_prepared(self, email: Email, draft: Draft) -> str: ...
