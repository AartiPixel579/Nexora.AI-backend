"""Who is calling chat-service: a client company's API key, checked by core (decision 0010).

    X-Publishable-Key: pk_...  the website widget; the browser's Origin must be allowed
    X-API-Key: sk_...          the client's own server

Browsers send no Origin header on a GET to their own site (the widget's polling while a
person has the chat, decision 0035). Then the website comes from the Referer (its scheme,
host and port only), which the browser sends with every request of the chat page.

Every call asks core (no cache): a revoked key stops working at once.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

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
        verified = core_client.verify_key(key, key_type, website_of(request))
    except core_client.KeyRefused as exc:
        if exc.status == 403:
            raise PermissionDenied(exc.message) from exc
        raise AuthenticationFailed(exc.message) from exc
    except core_client.CoreUnavailable as exc:
        raise ServiceUnavailable("The chat is not available right now.") from exc

    set_current_tenant(verified.tenant_id)
    return Client(tenant_id=verified.tenant_id, api_key_id=verified.api_key_id, channel=channel)


def website_of(request) -> str | None:
    """The calling website: the Origin header, or for GETs without it the Referer's origin
    ("https://shop.example:8443/page?x" -> "https://shop.example:8443")."""
    origin = request.headers.get("Origin")
    if origin and origin != "null":
        return origin
    referer = request.headers.get("Referer")
    if not referer:
        return None
    parts = urlsplit(referer)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"
