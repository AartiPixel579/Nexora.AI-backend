"""Current tenant for this request (B04 - Kiran).

Uses contextvars.ContextVar: every request (thread or asyncio task) has its own
value, so two requests running at the same time never see each other's tenant.

Who SETS the tenant:
- B10 / B11 authentication (Aarti), after checking a user JWT or an API key
- ServiceTokenAuthentication (this package), from a valid service token's tenant_id

Who READS the tenant:
- tenancy/db.py (Aarti, B09): SET LOCAL app.tenant_id for Row-Level Security
- log_context.py: adds tenant_id to every log line
- headers.py: passes it on to other services in internal calls

The tenant ID is always a uuid.UUID (strings are converted and checked).
"""
from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

_current_tenant: ContextVar[uuid.UUID | None] = ContextVar(
    "nexora_current_tenant", default=None
)


class TenantNotSetError(RuntimeError):
    """Raised by require_current_tenant() when no tenant is set for this request."""


def _to_uuid(value: uuid.UUID | str) -> uuid.UUID:
    """Return value as a UUID, or raise if it is not a valid tenant ID."""
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError as exc:
            raise ValueError(f"Tenant ID must be a UUID, got {value!r}") from exc
    raise TypeError(
        f"Tenant ID must be a UUID or a UUID string, got {type(value).__name__}"
    )


def set_current_tenant(tenant_id: uuid.UUID | str) -> Token:
    """Set the tenant for the current request.

    Returns a token; pass it to reset_current_tenant() to undo exactly this change.
    """
    return _current_tenant.set(_to_uuid(tenant_id))


def get_current_tenant() -> uuid.UUID | None:
    """Return the current tenant ID, or None if no tenant is set."""
    return _current_tenant.get()


def require_current_tenant() -> uuid.UUID:
    """Return the current tenant ID, or raise TenantNotSetError if none is set.

    Use this in code that must never run without a tenant (e.g. tenant-owned queries).
    """
    tenant_id = _current_tenant.get()
    if tenant_id is None:
        raise TenantNotSetError("No tenant is set for this request.")
    return tenant_id


def reset_current_tenant(token: Token | None = None) -> None:
    """Undo set_current_tenant(): with its token, restore the previous value;
    without a token, clear the tenant (used at the end of every request)."""
    if token is not None:
        _current_tenant.reset(token)
    else:
        _current_tenant.set(None)


@contextmanager
def tenant_context(tenant_id: uuid.UUID | str) -> Iterator[uuid.UUID]:
    """Run a block of code as a tenant, then restore the previous tenant.

    Useful in Celery tasks and tests:
        with tenant_context(tenant_id):
            ...
    """
    token = set_current_tenant(tenant_id)
    try:
        yield _current_tenant.get()
    finally:
        _current_tenant.reset(token)