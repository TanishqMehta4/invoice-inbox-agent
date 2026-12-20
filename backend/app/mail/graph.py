"""Microsoft Graph (Outlook) mail provider.

Auth uses MSAL with a persisted token cache, so the access token refreshes itself instead
of being pasted into .env by hand. Sign in once with:

    python -m app.mail.graph_login

This uses delegated permissions for a single mailbox, which is right for a demo. A
multi-customer deployment would use one app registration with application permissions
and admin consent per customer tenant.
"""

from __future__ import annotations

import contextlib
import os
import time
from datetime import datetime
from pathlib import Path

import httpx
import msal

from app.config import get_settings
from app.mail.base import FetchedMessage, SendError
from app.models import Draft, Email

GRAPH = "https://graph.microsoft.com/v1.0"
# MSAL adds openid/profile/offline_access itself and rejects them if passed explicitly.
SCOPES = ["User.Read", "Mail.ReadWrite", "Mail.Send"]


class GraphAuth:
    def __init__(self, client_id: str, authority: str, cache_path: str):
        if not client_id:
            raise SendError("GRAPH_CLIENT_ID is not set. See docs/connect-outlook.md.")
        self.cache_path = Path(cache_path)
        self.cache = msal.SerializableTokenCache()
        if self.cache_path.exists():
            self.cache.deserialize(self.cache_path.read_text())
        self.app = msal.PublicClientApplication(
            client_id, authority=authority, token_cache=self.cache
        )

    def _save(self) -> None:
        if self.cache.has_state_changed:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(self.cache.serialize())
            with contextlib.suppress(OSError):  # no-op on Windows
                os.chmod(self.cache_path, 0o600)

    def token(self) -> str:
        accounts = self.app.get_accounts()
        if not accounts:
            raise SendError("Not signed in to Microsoft Graph. Run: python -m app.mail.graph_login")
        result = self.app.acquire_token_silent(SCOPES, account=accounts[0])
        self._save()
        if not result or "access_token" not in result:
            raise SendError("Graph token refresh failed. Run: python -m app.mail.graph_login")
        return result["access_token"]

    def login_with_device_code(self) -> str:
        flow = self.app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            raise SendError(f"Could not start device code flow: {flow.get('error_description')}")
        print(flow["message"], flush=True)
        result = self.app.acquire_token_by_device_flow(flow)
        self._save()
        if "access_token" not in result:
            raise SendError(f"Sign-in failed: {result.get('error_description')}")
        return result.get("id_token_claims", {}).get("preferred_username", "signed in")


class GraphMailProvider:
    def __init__(self, auth: GraphAuth, transport: httpx.BaseTransport | None = None):
        self.auth = auth
        self.http = httpx.Client(base_url=GRAPH, timeout=30, transport=transport)

    @classmethod
    def from_settings(cls) -> GraphMailProvider:
        s = get_settings()
        return cls(GraphAuth(s.graph_client_id, s.graph_authority, s.graph_token_cache_path))

    def _request(self, method: str, path: str, *, retry: bool, **kwargs) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.auth.token()}", **kwargs.pop("headers", {})}
        attempts = 4 if retry else 1
        for attempt in range(attempts):
            resp = self.http.request(method, path, headers=headers, **kwargs)
            if resp.status_code not in (429, 503, 504) or attempt == attempts - 1:
                return resp
            time.sleep(float(resp.headers.get("Retry-After", 2**attempt)))
        return resp

    # Reads are safe to retry.
    def fetch_message(self, message_id: str) -> FetchedMessage:
        resp = self._request(
            "GET",
            f"/me/messages/{message_id}",
            retry=True,
            params={"$select": "id,subject,body,from,receivedDateTime,conversationId"},
            # Ask for the full body as plain text instead of the 255-character bodyPreview.
            headers={"Prefer": 'outlook.body-content-type="text"'},
        )
        if resp.status_code != 200:
            raise SendError(f"GET message failed: HTTP {resp.status_code} {resp.text[:300]}")
        m = resp.json()
        sender = (m.get("from") or {}).get("emailAddress") or {}
        return FetchedMessage(
            provider_message_id=m["id"],
            from_address=(sender.get("address") or "").lower(),
            from_name=sender.get("name") or "",
            subject=m.get("subject") or "",
            body=(m.get("body") or {}).get("content") or "",
            received_at=datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00")),
            conversation_id=m.get("conversationId"),
        )

    # Writes are NOT retried here. A failure surfaces as send_failed for a person to retry.
    def prepare_reply(self, email: Email, draft: Draft) -> str:
        resp = self._request(
            "POST",
            f"/me/messages/{email.provider_message_id}/createReply",
            retry=False,
            json={"comment": draft.body},
        )
        if resp.status_code not in (200, 201):
            raise SendError(f"createReply failed: HTTP {resp.status_code} {resp.text[:300]}")
        return resp.json()["id"]

    def send_prepared(self, email: Email, draft: Draft) -> str:
        if not draft.provider_draft_id:
            raise SendError("No prepared reply to send")
        resp = self._request("POST", f"/me/messages/{draft.provider_draft_id}/send", retry=False)
        if resp.status_code == 404:
            raise SendError(
                "The prepared reply is no longer in the mailbox. It may already have been "
                "sent: check Sent Items before doing anything else."
            )
        if resp.status_code not in (200, 202, 204):
            raise SendError(f"send failed: HTTP {resp.status_code} {resp.text[:300]}")
        return draft.provider_draft_id
