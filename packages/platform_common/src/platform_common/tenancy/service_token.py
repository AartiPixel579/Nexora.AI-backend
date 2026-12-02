"""Service-to-service tokens (B04 - Kiran).

When one of our services calls another (e.g. chat-service -> core-service), it sends a
short-lived signed token in the X-Service-Token header. The receiving service checks it
and then knows: which service is calling, that the token was meant for it, and
(optionally) which tenant the call is for.

Format (agreed with Aarti):
- JWT signed with HS256 using SERVICE_TOKEN_SECRET (shared by all our services)
- claims: iss = calling service, aud = target service, iat, exp (60 s), jti (unique ID),
  optional tenant_id (UUID)
- 10 seconds leeway for small clock differences between containers
- header X-Service-Token (Authorization is used by B10 for user JWTs)

Django settings used: SERVICE_NAME (this service's name), SERVICE_TOKEN_SECRET.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

import jwt
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework import authentication, exceptions

from platform_common.tenancy.context import _to_uuid, set_current_tenant

SERVICE_TOKEN_HEADER = "X-Service-Token"
ALGORITHM = "HS256"
DEFAULT_LIFETIME_SECONDS = 60
MAX_LIFETIME_SECONDS = 300
LEEWAY_SECONDS = 10
MIN_SECRET_LENGTH = 32
_REQUIRED_CLAIMS = ["iss", "aud", "iat", "exp", "jti"]


class ServiceTokenError(Exception):
    """The service token is missing, invalid, expired or not meant for this service."""


@dataclass(frozen=True)
class ServiceIdentity:
    """Who is calling, taken from a valid service token.

    For internal endpoints DRF puts this in request.user (and request.auth).
    """

    service: str               # the calling service (iss)
    tenant_id: uuid.UUID | None
    token_id: str              # jti
    expires_at: int            # exp, seconds since 1970

    @property
    def is_authenticated(self) -> bool:
        """Lets DRF's IsAuthenticated permission accept service callers."""
        return True


def _secret() -> str:
    secret = getattr(settings, "SERVICE_TOKEN_SECRET", "") or ""
    if len(secret) < MIN_SECRET_LENGTH:
        raise ImproperlyConfigured(
            f"SERVICE_TOKEN_SECRET must be set and at least {MIN_SECRET_LENGTH} characters long."
        )
    return secret


def _service_name() -> str:
    name = getattr(settings, "SERVICE_NAME", "") or ""
    if not name:
        raise ImproperlyConfigured("SERVICE_NAME must be set (e.g. 'chat-service').")
    return name


def create_service_token(
    audience: str,
    *,
    tenant_id: uuid.UUID | str | None = None,
    lifetime_seconds: int = DEFAULT_LIFETIME_SECONDS,
) -> str:
    """Create a token for calling the service named `audience` (e.g. 'core-service')."""
    if not audience:
        raise ValueError("audience (the target service name) is required.")
    if not 0 < lifetime_seconds <= MAX_LIFETIME_SECONDS:
        raise ValueError(f"lifetime_seconds must be between 1 and {MAX_LIFETIME_SECONDS}.")

    now = int(time.time())
    claims = {
        "iss": _service_name(),
        "aud": audience,
        "iat": now,
        "exp": now + lifetime_seconds,
        "jti": uuid.uuid4().hex,
    }
    if tenant_id is not None:
        claims["tenant_id"] = str(_to_uuid(tenant_id))
    return jwt.encode(claims, _secret(), algorithm=ALGORITHM)


def verify_service_token(token: str | None, *, audience: str | None = None) -> ServiceIdentity:
    """Check a token and return who is calling, or raise ServiceTokenError.

    By default the token must be meant for THIS service (SERVICE_NAME).
    """
    if not token or not isinstance(token, str):
        raise ServiceTokenError("Service token is missing.")

    try:
        claims = jwt.decode(
            token,
            _secret(),
            algorithms=[ALGORITHM],  # only HS256: blocks "alg: none" and algorithm tricks
            audience=audience or _service_name(),
            leeway=LEEWAY_SECONDS,
            options={"require": _REQUIRED_CLAIMS},
        )
    except jwt.ExpiredSignatureError as exc:
        raise ServiceTokenError("Service token has expired.") from exc
    except jwt.InvalidAudienceError as exc:
        raise ServiceTokenError("Service token is not meant for this service.") from exc
    except jwt.InvalidTokenError as exc:
        raise ServiceTokenError("Service token is invalid.") from exc

    issuer = claims["iss"]
    if not isinstance(issuer, str) or not issuer:
        raise ServiceTokenError("Service token has no calling service (iss).")
    if claims["exp"] - claims["iat"] > MAX_LIFETIME_SECONDS:
        raise ServiceTokenError("Service token lives too long.")

    tenant_id = None
    if claims.get("tenant_id") is not None:
        try:
            tenant_id = _to_uuid(claims["tenant_id"])
        except (TypeError, ValueError) as exc:
            raise ServiceTokenError("Service token has an invalid tenant_id.") from exc

    return ServiceIdentity(
        service=issuer,
        tenant_id=tenant_id,
        token_id=str(claims["jti"]),
        expires_at=int(claims["exp"]),
    )


class ServiceTokenAuthentication(authentication.BaseAuthentication):
    """DRF authentication for internal endpoints (service-to-service calls).

    - No X-Service-Token header: returns None, so other authentication classes can try.
    - Invalid token: 401 Unauthorized.
    - Valid token: request.user = ServiceIdentity. If the token has a tenant_id, it
      becomes the current tenant for this request (the middleware resets it afterwards).
    """

    def authenticate(self, request):
        token = request.headers.get(SERVICE_TOKEN_HEADER)
        if token is None:
            return None
        try:
            identity = verify_service_token(token)
        except ServiceTokenError as exc:
            raise exceptions.AuthenticationFailed(str(exc)) from exc
        if identity.tenant_id is not None:
            set_current_tenant(identity.tenant_id)
        return (identity, identity)

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) when authentication fails.
        return SERVICE_TOKEN_HEADER