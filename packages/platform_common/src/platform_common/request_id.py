"""Current request ID (B04 - Kiran).

Every request gets an ID. If the caller sent a safe X-Request-ID header we keep it,
otherwise we create a new one. The same ID is added to every log line and passed on
to other services, so one user action can be followed across all services.

Stored in a ContextVar, like the tenant: each request has its own value.
"""
from __future__ import annotations

import re
import uuid
from contextvars import ContextVar, Token

_current_request_id: ContextVar[str | None] = ContextVar(
    "nexora_current_request_id", default=None
)

# Only accept short, safe IDs from outside: letters, digits and - _ . :
# (no spaces or line breaks, so nobody can inject fake lines into our logs).
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def new_request_id() -> str:
    """Create a new random request ID, e.g. '3f2a9c0e-...'."""
    return str(uuid.uuid4())


def is_valid_request_id(value: object) -> bool:
    """True if value is a string that is safe to use as a request ID."""
    return isinstance(value, str) and bool(_SAFE_REQUEST_ID.fullmatch(value))


def request_id_from_header(value: str | None) -> str:
    """Return the caller's request ID if it is safe, otherwise a new one."""
    if is_valid_request_id(value):
        return value  # type: ignore[return-value]
    return new_request_id()


def set_current_request_id(request_id: str) -> Token:
    """Set the request ID for the current request. Returns a token for reset."""
    if not is_valid_request_id(request_id):
        raise ValueError(f"Invalid request ID: {request_id!r}")
    return _current_request_id.set(request_id)


def get_current_request_id() -> str | None:
    """Return the current request ID, or None outside a request."""
    return _current_request_id.get()


def reset_current_request_id(token: Token | None = None) -> None:
    """With a token, restore the previous value; without, clear the request ID."""
    if token is not None:
        _current_request_id.reset(token)
    else:
        _current_request_id.set(None)