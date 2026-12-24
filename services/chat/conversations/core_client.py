"""chat-service -> core-service (internal endpoints, service token).

- verify_key(): is this client's API key valid, and for which tenant?
  (POST /internal/v1/api-keys/verify, decision 0010). Never cached: a revoked key is
  refused at once.
- report_usage(): usage events for analytics and plan limits (POST /internal/v1/usage-events,
  B31). Best effort: a failure is logged, the visitor still gets the answer.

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


def _call(method: str, path: str, body: dict, tenant_id=None) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"{settings.CORE_SERVICE_URL}{path}",
        data=json.dumps(body, default=str).encode(),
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
class TenantBasics:
    """What the chat needs from the tenant settings (B12)."""

    display_name: str
    chatbot_name: str
    languages: list[str]
    default_language: str
    show_sources: bool = False  # the widget gets the sources of answers (decision 0032)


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
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        logger.warning("tenant settings not available: %s", type(exc).__name__)
        return FALLBACK
