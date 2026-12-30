"""chat-service -> core-service (internal endpoints, service token).

- verify_key(): is this client's API key valid, and for which tenant?
  (POST /internal/v1/api-keys/verify, decision 0010). Never cached: a revoked key is
  refused at once.
- report_usage(): usage events for analytics and plan limits (POST /internal/v1/usage-events,
  B31). Best effort: a failure is logged, the visitor still gets the answer.
- query_types(), open_ticket(), add_summary(): handing a question over to a person
  (decision 0035; GET /internal/v1/query-types, POST /internal/v1/tickets,
  PUT /internal/v1/tickets/{id}/suggestion). Failures raise CoreUnavailable.
- image_sources() / image_url(): the knowledge pictures the chatbot may show (decision 0041;
  GET /internal/v1/knowledge-images, GET /internal/v1/knowledge-images/{id}/url).

Plain urllib (no new library). Question texts are never logged.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass

from django.conf import settings

from platform_common.tenancy.service_token import SERVICE_TOKEN_HEADER, create_service_token

logger = logging.getLogger(__name__)

CORE = "core-service"


class KeyRefused(Exception):
    """core refused the key: status 401 or 403, with core's message."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class CoreUnavailable(Exception):
    """core could not be reached or answered something unexpected."""


@dataclass(frozen=True)
class VerifiedKey:
    tenant_id: uuid.UUID
    api_key_id: uuid.UUID
    type: str


def _call(method: str, path: str, body: dict | None, tenant_id=None) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"{settings.CORE_SERVICE_URL}{path}",
        data=None if body is None else json.dumps(body, default=str).encode(),
        method=method,
        headers={
            "Content-Type": "application/json",
            SERVICE_TOKEN_HEADER: create_service_token(CORE, tenant_id=tenant_id),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.CORE_TIMEOUT_SECONDS) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read() or b"{}")
        except ValueError:
            payload = {}
        return exc.code, payload
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise CoreUnavailable(f"core-service is not reachable: {type(exc).__name__}") from exc


def verify_key(key: str, key_type: str, origin: str | None) -> VerifiedKey:
    status, payload = _call(
        "POST", "/internal/v1/api-keys/verify", {"key": key, "type": key_type, "origin": origin}
    )
    if status == 200:
        return VerifiedKey(
            tenant_id=uuid.UUID(payload["tenant_id"]),
            api_key_id=uuid.UUID(payload["api_key_id"]),
            type=payload["type"],
        )
    if status in (401, 403):
        message = payload.get("error", {}).get("message") or "Invalid API key."
        raise KeyRefused(status, message)
    logger.warning("core answered %s to the key check", status)
    raise CoreUnavailable(f"core-service answered {status}")


def report_usage(tenant_id: uuid.UUID, events: list[dict]) -> None:
    try:
        status, _ = _call("POST", "/internal/v1/usage-events", {"events": events}, tenant_id)
        if status != 202:
            logger.warning("core answered %s to usage events", status)
    except CoreUnavailable as exc:
        logger.warning("usage events not sent: %s", exc)


@dataclass(frozen=True)
class QueryType:
    id: uuid.UUID
    name: str
    description: str
    example: str
    is_general: bool


@dataclass(frozen=True)
class OpenedTicket:
    id: uuid.UUID
    assignee_name: str | None  # None: nobody available, the ticket waits
    query_type_name: str | None


def query_types(tenant_id: uuid.UUID) -> list[QueryType]:
    """The company's query types, for sorting a handed-over question (decision 0035)."""
    status, payload = _call("GET", "/internal/v1/query-types", None, tenant_id)
    if status != 200:
        raise CoreUnavailable(f"core-service answered {status} to the query types")
    return [
        QueryType(
            id=uuid.UUID(item["id"]),
            name=item["name"],
            description=item.get("description") or "",
            example=item.get("example") or "",
            is_general=item.get("is_general") is True,
        )
        for item in payload.get("items", [])
    ]


def open_ticket(
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    reason: str,
    query_type_id: uuid.UUID | None,
    question: str | None,
) -> OpenedTicket:
    """Open (or get the open) ticket; core assigns it to an available specialist at once."""
    status, payload = _call(
        "POST",
        "/internal/v1/tickets",
        {
            "conversation_id": str(conversation_id),
            "reason": reason,
            "query_type_id": str(query_type_id) if query_type_id else None,
            "question": (question or "")[:4000] or None,
        },
        tenant_id,
    )
    if status not in (200, 201):
        raise CoreUnavailable(f"core-service answered {status} to the new ticket")
    assignee = payload.get("assignee") or {}
    query_type = payload.get("query_type") or {}
    return OpenedTicket(
        id=uuid.UUID(payload["id"]),
        assignee_name=assignee.get("name"),
        query_type_name=query_type.get("name"),
    )


def add_summary(tenant_id: uuid.UUID, ticket_id: uuid.UUID, summary: str) -> None:
    """Mira's summary for the specialist. Best effort: the ticket is already open."""
    try:
        status, _ = _call(
            "PUT", f"/internal/v1/tickets/{ticket_id}/suggestion", {"summary": summary}, tenant_id
        )
        if status != 200:
            logger.warning("core answered %s to the ticket summary", status)
    except CoreUnavailable as exc:
        logger.warning("ticket summary not sent: %s", exc)


@dataclass(frozen=True)
class TenantBasics:
    """What the chat needs from the tenant settings (B12)."""

    display_name: str
    chatbot_name: str
    languages: list[str]
    default_language: str
    show_sources: bool = False  # the widget gets the sources of answers (decision 0032)
    # Hand questions over to a person (decision 0035): enabled_features.human_handoff;
    # core already switches it off while HIDDEN_FEATURES hides it
    human_handoff: bool = False


# Core not reachable: English, and no sources for the widget (the safe side)
FALLBACK = TenantBasics(display_name="", chatbot_name="", languages=["en"], default_language="en")


def tenant_basics(tenant_id: uuid.UUID) -> TenantBasics:
    """The tenant's name, bot name, languages and show_sources (GET /internal/v1/tenant/settings).
    If core cannot be reached, English defaults: the chat still works."""
    request = urllib.request.Request(
        f"{settings.CORE_SERVICE_URL}/internal/v1/tenant/settings",
        headers={SERVICE_TOKEN_HEADER: create_service_token(CORE, tenant_id=tenant_id)},
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.CORE_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read())
        return TenantBasics(
            display_name=data.get("display_name") or "",
            chatbot_name=data.get("chatbot_name") or "",
            languages=list(data.get("languages") or ["en"]),
            default_language=data.get("default_language") or "en",
            show_sources=data.get("show_sources") is True,
            human_handoff=(data.get("enabled_features") or {}).get("human_handoff") is True,
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        logger.warning("tenant settings not available: %s", type(exc).__name__)
        return FALLBACK


# ---------------------------------------------------------------------
# Pictures (decision 0041)
# ---------------------------------------------------------------------
def image_sources(tenant_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """{source id: name} of the tenant's pictures. Core not reachable: none (the answer is
    still given, only without a picture)."""
    try:
        status, payload = _call("GET", "/internal/v1/knowledge-images", None, tenant_id)
    except CoreUnavailable as exc:
        logger.warning("knowledge pictures not available: %s", exc)
        return {}
    if status != 200:
        logger.warning("knowledge pictures not available: core answered %s", status)
        return {}
    try:
        return {uuid.UUID(item["id"]): str(item["name"]) for item in payload.get("items", [])}
    except (KeyError, TypeError, ValueError):
        logger.warning("knowledge pictures not available: unexpected answer")
        return {}


@dataclass(frozen=True)
class ImageUrl:
    url: str
    name: str
    content_type: str
    expires_at: str


def image_url(tenant_id: uuid.UUID, source_id: uuid.UUID) -> ImageUrl | None:
    """A short-lived link to one picture; None when core has no such picture (any more)."""
    status, payload = _call(
        "GET", f"/internal/v1/knowledge-images/{source_id}/url", None, tenant_id
    )
    if status == 404:
        return None
    if status != 200:
        raise CoreUnavailable(f"core-service answered {status} for a picture link")
    try:
        return ImageUrl(
            url=payload["url"],
            name=payload["name"],
            content_type=payload["content_type"],
            expires_at=payload["expires_at"],
        )
    except KeyError as exc:
        raise CoreUnavailable("core-service gave an unexpected picture link") from exc
