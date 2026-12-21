"""Audit events for core's audit log, from every service (POST /internal/v1/audit-events).

    from platform_common import audit

    audit.record_after_commit(
        request.user.tenant_id,
        audit.event(
            "form_template.archived",
            actor=audit.user(request.user.id),
            target=("form_template", template.id),
            metadata={"name": template.name, "version": template.version},
        ),
    )

- Sent with a service token (the tenant is in the token), only after the database commit,
  so the log never shows something that was rolled back.
- Best effort, with retries: core down -> 3 more tries (0.5 s, 1 s, 2 s), then the events
  are logged as lost (action and target only, never the metadata). That is enough for
  template actions (decision 0024, point 5); events that must never be lost (vault reveals)
  use an outbox table instead.
- Never put customer data in metadata: names of things, versions, counts. Not values.

Django settings used: CORE_SERVICE_URL (default http://core:8001), CORE_TIMEOUT_SECONDS
(default 5), SERVICE_TOKEN_SECRET (for the service token).
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime

from django.conf import settings
from django.db import transaction

from platform_common.request_id import get_current_request_id
from platform_common.tenancy.service_token import SERVICE_TOKEN_HEADER, create_service_token

logger = logging.getLogger("platform_common.audit")

CORE = "core-service"
PATH = "/internal/v1/audit-events"
MAX_EVENTS = 100  # per call (core.yaml, AuditEventsRequest)
PAUSES = (0.5, 1.0, 2.0)  # between the tries


def user(user_id) -> dict:
    return {"type": "user", "id": str(user_id)}


def api_key(api_key_id) -> dict:
    return {"type": "api_key", "id": str(api_key_id)}


def service(name: str | None = None) -> dict:
    return {"type": "service", "id": name or getattr(settings, "SERVICE_NAME", None)}


def event(
    action: str,
    *,
    actor: dict,
    target: tuple[str, object] | None = None,
    metadata: dict | None = None,
) -> dict:
    """One event as core.yaml's AuditEventIn; occurred_at and request_id filled in now."""
    return {
        "action": action,
        "actor": actor,
        "target": {"type": target[0], "id": str(target[1])} if target else None,
        "occurred_at": datetime.now(UTC).isoformat(),
        "request_id": get_current_request_id(),
        "metadata": metadata or {},
    }


def send(tenant_id: uuid.UUID | str, *events: dict, sleep=time.sleep) -> bool:
    """Send now; True when core has them. Retries only when core is down or busy."""
    if not events:
        return True
    ok = True
    for start in range(0, len(events), MAX_EVENTS):
        ok = _send_batch(tenant_id, list(events[start : start + MAX_EVENTS]), sleep) and ok
    return ok


def record_after_commit(tenant_id: uuid.UUID | str, *events: dict) -> None:
    """Send once the current database transaction has committed (never on rollback)."""
    transaction.on_commit(lambda: send(tenant_id, *events), robust=True)


def _send_batch(tenant_id, events: list[dict], sleep) -> bool:
    base = getattr(settings, "CORE_SERVICE_URL", "http://core:8001").rstrip("/")
    timeout = float(getattr(settings, "CORE_TIMEOUT_SECONDS", 5))
    body = json.dumps({"events": events}, default=str).encode()
    problem = ""
    for attempt in range(len(PAUSES) + 1):
        if attempt:
            sleep(PAUSES[attempt - 1])
        request = urllib.request.Request(
            base + PATH,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                # A new token per try: each token is short-lived and used once
                SERVICE_TOKEN_HEADER: create_service_token(CORE, tenant_id=tenant_id),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
                if 200 <= response.status < 300:
                    return True
                problem = f"HTTP {response.status}"
        except urllib.error.HTTPError as exc:
            problem = f"HTTP {exc.code}"
            if exc.code < 500 and exc.code != 429:
                break  # our request is wrong: trying again does not help
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            problem = type(exc).__name__
    logger.error(
        "audit events lost (%s): %s",
        problem,
        ", ".join(f"{e['action']} {(e.get('target') or {}).get('id', '')}" for e in events),
    )
    return False
