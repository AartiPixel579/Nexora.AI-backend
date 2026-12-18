"""Logging in with an API key (B11) - B11's "Done when":
a request with a valid key is linked to the right tenant; revoked or wrong-domain keys
are refused.

    X-API-Key: sk_...           SecretKeyAuthentication       (client's own server)
    X-Publishable-Key: pk_...   PublishableKeyAuthentication  (website widget)
                                + the browser's Origin must be in allowed_domains

For a valid key:
1. find its tenant in ApiKeyDirectory (by hash),
2. set that tenant as the current tenant -> Row-Level Security applies,
3. load the key UNDER RLS and check it is not revoked and the company is active.
request.user is then an ApiKeyIdentity (not a User): it has no role, so endpoints decide
separately whether keys are allowed (see permissions.IsSecretKey).

Unknown, malformed or revoked key -> 401. Publishable key from a website that is not in
allowed_domains (or no Origin at all) -> 403.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied

from api_keys.keys import hash_key, looks_like_a_key, origin_host
from api_keys.models import ApiKey, ApiKeyDirectory
from platform_common.tenancy.context import set_current_tenant
from tenants.models import Tenant

# last_used_at is updated at most this often per key (not one write per request)
LAST_USED_EVERY = timedelta(minutes=1)
INVALID = "Invalid or revoked API key."
WRONG_WEBSITE = "This website is not allowed to use this key."


@dataclass(frozen=True)
class ApiKeyIdentity:
    """Who is calling: a company's API key (request.user for key logins)."""

    api_key: ApiKey

    is_authenticated = True
    is_anonymous = False
    role = None  # not a person: HasRole never matches

    @property
    def tenant(self) -> Tenant:
        return self.api_key.tenant

    @property
    def tenant_id(self):
        return self.api_key.tenant_id

    @property
    def type(self) -> str:
        return self.api_key.type


def check_key(raw_key: str | None, key_type: str, origin: str | None = None) -> ApiKey:
    """Every check for an API key, in one place (key logins here and the internal verify
    endpoint for chat, forms and voice, decision 0010).

    Valid key -> the ApiKey (its tenant is then the current tenant, for Row-Level Security).
    Unknown, malformed or revoked key, the other type, an inactive company -> 401.
    A publishable key from a website not in allowed_domains (or no Origin at all) -> 403.
    Our own chat page (CHAT_PAGE_HOSTS) is accepted for every publishable key; the page
    itself only lets the company's websites show the bubble.
    """
    key = (raw_key or "").strip()
    if not looks_like_a_key(key, key_type):
        raise AuthenticationFailed(INVALID)

    entry = ApiKeyDirectory.objects.filter(key_hash=hash_key(key)).first()
    if entry is None:
        raise AuthenticationFailed(INVALID)

    set_current_tenant(entry.tenant_id)
    api_key = ApiKey.objects.select_related("tenant").filter(id=entry.api_key_id).first()
    if (
        api_key is None
        or api_key.is_revoked
        or api_key.type != key_type
        or api_key.tenant.status != Tenant.Status.ACTIVE
    ):
        raise AuthenticationFailed(INVALID)

    if key_type == ApiKey.Type.PUBLISHABLE:
        if not website_allowed(api_key, origin_host(origin)):
            raise PermissionDenied(WRONG_WEBSITE)

    _note_use(api_key)
    return api_key


def website_allowed(api_key: ApiKey, host: str | None) -> bool:
    """One of the company's websites, or our own chat page (CHAT_PAGE_HOSTS)."""
    if host is None:
        return False
    return host in api_key.allowed_domains or host in settings.CHAT_PAGE_HOSTS


class _ApiKeyAuthentication(BaseAuthentication):
    KEY_TYPE: str = ""
    HEADER: str = ""

    def authenticate(self, request):
        key = request.headers.get(self.HEADER)
        if key is None:
            return None  # no key: other authentication may apply, else 401
        api_key = check_key(key, self.KEY_TYPE, request.headers.get("Origin"))
        return ApiKeyIdentity(api_key), api_key

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) when the key is missing or invalid
        return f'{self.HEADER} realm="api"'


class SecretKeyAuthentication(_ApiKeyAuthentication):
    KEY_TYPE = ApiKey.Type.SECRET
    HEADER = "X-API-Key"


class PublishableKeyAuthentication(_ApiKeyAuthentication):
    """The browser's Origin must be in the key's allowed_domains (checked in check_key)."""

    KEY_TYPE = ApiKey.Type.PUBLISHABLE
    HEADER = "X-Publishable-Key"


def _note_use(api_key: ApiKey) -> None:
    now = timezone.now()
    if api_key.last_used_at and now - api_key.last_used_at < LAST_USED_EVERY:
        return
    ApiKey.objects.filter(id=api_key.id).filter(
        Q(last_used_at__isnull=True) | Q(last_used_at__lt=now - LAST_USED_EVERY)
    ).update(last_used_at=now)
