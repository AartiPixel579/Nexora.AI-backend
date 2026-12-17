"""Who is calling chat-service: a client company's API key, checked by core (decision 0010).

    X-Publishable-Key: pk_...  the website widget; the browser's Origin must be allowed
    X-API-Key: sk_...          the client's own server

Every call asks core (no cache): a revoked key stops working at once.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from rest_framework.exceptions import AuthenticationFailed, PermissionDenied

from conversations import core_client
from platform_common.errors import ServiceUnavailable
from platform_common.tenancy.context import set_current_tenant


@dataclass(frozen=True)
class Client:
    tenant_id: uuid.UUID
    api_key_id: uuid.UUID
    channel: str  # "widget" (publishable key) or "api" (secret key)


def client_from(request) -> Client:
    """The calling company, or 401 / 403 (no key, invalid key, wrong website)."""
    publishable = request.headers.get("X-Publishable-Key")
    secret = request.headers.get("X-API-Key")
    if publishable:
        key, key_type, channel = publishable, "publishable", "widget"
    elif secret:
        key, key_type, channel = secret, "secret", "api"
    else:
        raise AuthenticationFailed("An API key is needed (X-Publishable-Key or X-API-Key).")

    try:
        verified = core_client.verify_key(key, key_type, request.headers.get("Origin"))
    except core_client.KeyRefused as exc:
        if exc.status == 403:
            raise PermissionDenied(exc.message) from exc
        raise AuthenticationFailed(exc.message) from exc
    except core_client.CoreUnavailable as exc:
        raise ServiceUnavailable("The chat is not available right now.") from exc

    set_current_tenant(verified.tenant_id)
    return Client(tenant_id=verified.tenant_id, api_key_id=verified.api_key_id, channel=channel)
