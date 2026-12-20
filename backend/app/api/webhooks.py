"""Microsoft Graph change notifications.

The handler does no real work: it checks the clientState, queues a job and answers 202
straight away. Graph expects a fast response and retries slow or failing endpoints, and
fetching the message plus calling a model can take seconds. The worker does the rest.
"""

from __future__ import annotations

import hashlib
import hmac
import logging

from fastapi import APIRouter, Request, Response
from fastapi.responses import PlainTextResponse

from app.db import system_session
from app.models import GraphSubscription
from app.services.pipeline import enqueue

log = logging.getLogger(__name__)
router = APIRouter(tags=["webhooks"])


@router.post("/webhooks/graph")
async def graph_notifications(request: Request) -> Response:
    # Subscription validation: echo the token back as plain text.
    token = request.query_params.get("validationToken")
    if token is not None:
        return PlainTextResponse(token)

    try:
        payload = await request.json()
    except ValueError:
        return Response(status_code=400)

    accepted = rejected = 0
    with system_session() as s:
        for n in payload.get("value", []) if isinstance(payload, dict) else []:
            sub = s.get(GraphSubscription, str(n.get("subscriptionId", "")))
            given = hashlib.sha256(str(n.get("clientState", "")).encode()).hexdigest()
            if sub is None or not hmac.compare_digest(sub.client_state_hash, given):
                rejected += 1
                continue
            message_id = (n.get("resourceData") or {}).get("id")
            if not message_id:
                rejected += 1
                continue
            enqueue(
                s,
                sub.tenant_id,
                "fetch_graph_message",
                {"mailbox_id": str(sub.mailbox_id), "message_id": message_id},
                dedupe_key=f"graph:{sub.mailbox_id}:{message_id}",
            )
            accepted += 1
        s.commit()
    if rejected:
        log.warning(
            "Ignored %s Graph notification(s) with unknown subscription or bad clientState",
            rejected,
        )
    return Response(status_code=202)
