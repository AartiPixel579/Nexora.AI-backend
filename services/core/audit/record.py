"""Writing audit events (B29).

    from audit.record import record, record_after

    record(request, "api_key.revoked", target=("api_key", key.id))

record()        Saved in the request's own transaction (ATOMIC_REQUESTS): if the action
                fails and is rolled back, its audit event is rolled back too, so the
                log never claims something happened that did not.
record_after()  For refused attempts (wrong password, 403): the request ends with an
                error, which rolls its transaction back. These events are kept on the
                request and saved by AuditMiddleware AFTER the response, in their own
                transaction, so they survive.

Who did it (the actor), the request ID and the caller's IP address are taken from the
request. Metadata holds small facts only: IDs, field names, roles - never message text,
emails, passwords or keys.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import uuid
from collections.abc import Mapping
from typing import Any

from django.conf import settings
from django.utils import timezone

from audit.models import AuditEvent
from platform_common.request_id import get_current_request_id
from platform_common.tenancy.context import get_current_tenant
from platform_common.tenancy.service_token import ServiceIdentity

logger = logging.getLogger("nexora.audit")

SOURCE = "core"
ACTION = re.compile(r"^[a-z_]+\.[a-z_]+$")  # <resource>.<verb>, as in the contract

Actor = tuple[str, Any]  # ("user", <id>), ("api_key", <id>), ("service", <name>), ...
Target = tuple[str, Any]  # ("api_key", <id>), ...

# Where AuditMiddleware finds the events to save after the response
PENDING = "_audit_after_response"


# ---------------------------------------------------------------------
# Who, from where
# ---------------------------------------------------------------------
def actor_of(request) -> Actor:
    """The logged-in caller of this request."""
    from accounts.models import User
    from api_keys.authentication import ApiKeyIdentity

    user = getattr(request, "user", None)
    if isinstance(user, User):
        return (AuditEvent.ActorType.USER, user.id)
    if isinstance(user, ApiKeyIdentity):
        return (AuditEvent.ActorType.API_KEY, user.api_key.id)
    if isinstance(user, ServiceIdentity):
        return (AuditEvent.ActorType.SERVICE, user.service)
    return (AuditEvent.ActorType.SYSTEM, None)


def tenant_of(request) -> uuid.UUID | None:
    user = getattr(request, "user", None)
    return getattr(user, "tenant_id", None) or get_current_tenant()


def client_ip(request) -> str | None:
    """The caller's IP address.

    Behind proxies (the dashboard's Next.js server, later the load balancer) the direct
    peer is the proxy. TRUSTED_PROXY_HOPS says how many proxies of OURS stand in front of
    core; the address they saw is that many entries from the end of X-Forwarded-For.
    Entries further left were written by the caller and could be faked, so they are
    never used. With 0 hops, X-Forwarded-For is ignored.
    """
    meta = getattr(request, "META", {})
    hops = getattr(settings, "TRUSTED_PROXY_HOPS", 0)
    candidate = meta.get("REMOTE_ADDR")
    if hops > 0:
        forwarded = [part.strip() for part in meta.get("HTTP_X_FORWARDED_FOR", "").split(",")]
        forwarded = [part for part in forwarded if part]
        if len(forwarded) >= hops:
            candidate = forwarded[-hops]
    try:
        return str(ipaddress.ip_address(candidate)) if candidate else None
    except ValueError:
        return None


# ---------------------------------------------------------------------
# Building and saving events
# ---------------------------------------------------------------------
def _build(
    request,
    action: str,
    *,
    target: Target | None,
    metadata: Mapping[str, Any] | None,
    actor: Actor | None,
    tenant_id,
) -> AuditEvent:
    if not ACTION.fullmatch(action):
        raise ValueError(f"Audit action must look like resource.verb, not {action!r}")
    actor_type, actor_id = actor or actor_of(request)
    facts = dict(metadata or {})
    ip = client_ip(request)
    if ip:
        facts["ip"] = ip
    return AuditEvent(
        tenant_id=tenant_id or tenant_of(request),
        action=action,
        actor_type=actor_type,
        actor_id=None if actor_id is None else str(actor_id),
        target_type=target[0] if target else None,
        target_id=None if not target or target[1] is None else str(target[1]),
        occurred_at=timezone.now(),
        request_id=get_current_request_id(),
        source=SOURCE,
        metadata=facts,
    )


def record(
    request,
    action: str,
    *,
    target: Target | None = None,
    metadata: Mapping[str, Any] | None = None,
    actor: Actor | None = None,
    tenant_id=None,
) -> AuditEvent:
    """Save an event now, in the request's transaction (as the current tenant)."""
    event = _build(
        request, action, target=target, metadata=metadata, actor=actor, tenant_id=tenant_id
    )
    event.save(force_insert=True)
    return event


def record_after(
    request,
    action: str,
    *,
    target: Target | None = None,
    metadata: Mapping[str, Any] | None = None,
    actor: Actor | None = None,
    tenant_id=None,
) -> None:
    """Save an event after the response, so a rolled-back request cannot undo it."""
    event = _build(
        request, action, target=target, metadata=metadata, actor=actor, tenant_id=tenant_id
    )
    if event.tenant_id is None:  # e.g. an unknown email: no company to log it for
        logger.warning("audit event without tenant not saved: %s", action)
        return
    http_request = getattr(request, "_request", request)  # DRF wraps Django's request
    pending = getattr(http_request, PENDING, None)
    if pending is None:
        pending = []
        setattr(http_request, PENDING, pending)
    pending.append(event)
