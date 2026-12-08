"""Delivering an agent's reply into the conversation (B22 -> chat-service, B19).

Nothing reaches the end user until an agent sends it: POST /v1/tickets/{id}/replies
calls chat-service's internal endpoint (docs/openapi/chat.yaml):

    POST {CHAT_SERVICE_URL}/internal/v1/conversations/{conversation_id}/agent-messages
    {message, ticket_id, agent: {id, name}}   with a service token for the tenant

TICKET_REPLY_DELIVERY chooses how:
    "chat-service"  (default, production) send it as above
    "log"           only write a log line, for laptops until chat-service has the
                    endpoint (B19); the reply text itself is never logged
Decision: docs/decisions/0012-tickets.md
"""

from __future__ import annotations

import logging

import httpx
from django.conf import settings

from platform_common.errors import Conflict, ServiceUnavailable
from platform_common.headers import internal_headers

logger = logging.getLogger(__name__)

CHAT_SERVICE = "chat-service"
TIMEOUT_SECONDS = 10.0


def _http_client() -> httpx.Client:
    """A new HTTP client (tests replace this with a fake chat-service)."""
    return httpx.Client(timeout=TIMEOUT_SECONDS)


def deliver_reply(ticket, message: str, agent) -> None:
    """Send the reply to the user's conversation, or raise an error for the agent.

    Raises ServiceUnavailable (503) if chat-service cannot be reached or fails, and
    Conflict (409) if chat-service refuses (e.g. the conversation no longer exists).
    """
    mode = settings.TICKET_REPLY_DELIVERY
    if mode == "log":
        logger.info(
            "Ticket reply NOT delivered (TICKET_REPLY_DELIVERY=log): ticket=%s "
            "conversation=%s length=%d",
            ticket.id,
            ticket.conversation_id,
            len(message),
        )
        return

    url = (
        f"{settings.CHAT_SERVICE_URL.rstrip('/')}"
        f"/internal/v1/conversations/{ticket.conversation_id}/agent-messages"
    )
    body = {
        "message": message,
        "ticket_id": str(ticket.id),
        "agent": {"id": str(agent.id), "name": agent.name},
    }
    try:
        with _http_client() as client:
            response = client.post(
                url, json=body, headers=internal_headers(CHAT_SERVICE, tenant_id=ticket.tenant_id)
            )
    except httpx.HTTPError as exc:
        logger.warning("chat-service not reachable for ticket %s: %s", ticket.id, exc)
        raise ServiceUnavailable(
            "The reply could not be delivered: the chat service is not reachable. "
            "Nothing was sent; please try again."
        ) from exc

    if response.status_code == 201:
        return
    if response.status_code in (404, 409):
        logger.warning(
            "chat-service refused the reply for ticket %s: HTTP %s",
            ticket.id,
            response.status_code,
        )
        raise Conflict("The conversation can no longer receive messages.")
    logger.error(
        "chat-service failed to store the reply for ticket %s: HTTP %s",
        ticket.id,
        response.status_code,
    )
    raise ServiceUnavailable(
        "The reply could not be delivered by the chat service. Nothing was sent; please try again."
    )
