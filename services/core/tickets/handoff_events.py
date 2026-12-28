"""Telling chat-service what happened to a ticket, so the visitor sees it (decision 0035).

    POST {CHAT_SERVICE_URL}/internal/v1/conversations/{conversation_id}/handoff-events
    {event_id, event, ticket_id, agent, query_type_name}    (service token for the tenant)

event: assigned ("X has joined the chat"), waiting ("Our <type> team is busy..."),
resolved ("X has left the chat"), reopened. chat-service writes the system message in the
visitor's language. Sent after the database commit; event_id makes a retry safe.
A failure is logged and does not undo the action: the specialist's work is saved, and the
visitor sees the next message anyway. TICKET_REPLY_DELIVERY=log only logs (laptops).
"""

from __future__ import annotations

import logging

import httpx
from django.conf import settings
from django.db import transaction

from platform_common.headers import internal_headers
from tickets import delivery

logger = logging.getLogger(__name__)

ASSIGNED, WAITING, RESOLVED, REOPENED = "assigned", "waiting", "resolved", "reopened"


def notify(ticket, event, kind: str, *, agent=None) -> None:
    """Send after the current transaction commits (nothing if it is rolled back)."""
    body = {
        "event_id": str(event.id),
        "event": kind,
        "ticket_id": str(ticket.id),
        "agent": {"id": str(agent.id), "name": agent.name} if agent else None,
        "query_type_name": ticket.query_type.name if ticket.query_type_id else None,
    }
    tenant_id, conversation_id = ticket.tenant_id, ticket.conversation_id
    transaction.on_commit(lambda: _send(tenant_id, conversation_id, body))


def _send(tenant_id, conversation_id, body: dict) -> None:
    if settings.TICKET_REPLY_DELIVERY == "log":
        logger.info(
            "Handoff event NOT sent (TICKET_REPLY_DELIVERY=log): %s for ticket %s",
            body["event"],
            body["ticket_id"],
        )
        return
    url = (
        f"{settings.CHAT_SERVICE_URL.rstrip('/')}"
        f"/internal/v1/conversations/{conversation_id}/handoff-events"
    )
    try:
        with delivery._http_client() as client:
            response = client.post(
                url,
                json=body,
                headers=internal_headers(delivery.CHAT_SERVICE, tenant_id=tenant_id),
            )
    except httpx.HTTPError as exc:
        logger.warning("Handoff event %s not delivered: %s", body["event"], exc)
        return
    if response.status_code not in (200, 201):
        logger.warning(
            "chat-service did not take handoff event %s for ticket %s: HTTP %s",
            body["event"],
            body["ticket_id"],
            response.status_code,
        )
