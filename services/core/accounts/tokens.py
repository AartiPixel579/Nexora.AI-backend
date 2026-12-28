"""Login tokens for dashboard users (B10).

Access token  JWT, 15 minutes. Sent as "Authorization: Bearer <token>" on every
              request. Claims: typ=access, sub (user id), tenant_id, role, iat, exp, jti.
Refresh token JWT, 7 days. Only used at POST /v1/auth/refresh and /logout.
              Every refresh token is also a row in the refresh_tokens table
              (tenant-owned, RLS), so it can be revoked.

Rotation: each refresh returns a NEW refresh token and revokes the old one.
Using an already revoked refresh token again means it was probably stolen,
so every token of that login (the "family") is revoked and the user must log
in again.

Both are signed with JWT_SECRET_KEY (HS256) - a secret used for nothing else.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import jwt
from django.conf import settings
from django.utils import timezone

ALGORITHM = "HS256"
ISSUER = "nexora-core"
ACCESS = "access"
REFRESH = "refresh"
LEEWAY_SECONDS = 10  # small clock differences between servers
REQUIRED_CLAIMS = ["typ", "sub", "tenant_id", "iat", "exp", "jti", "iss"]


class TokenError(Exception):
    """The token is missing, malformed, expired, revoked or of the wrong type."""


class RefreshTokenReused(TokenError):
    """An old refresh token was used again: maybe stolen. Its whole login is revoked."""

    def __init__(self, message: str, user_id) -> None:
        super().__init__(message)
        self.user_id = user_id


@dataclass(frozen=True)
class TokenPair:
    access: str
    refresh: str


# ---------------------------------------------------------------------
# Encoding / decoding
# ---------------------------------------------------------------------
def _encode(claims: dict) -> str:
    return jwt.encode(claims, settings.JWT_SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str, expected_type: str) -> dict:
    """Check signature, expiry, issuer and type; return the claims."""
    try:
        claims = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[ALGORITHM],  # never trust the algorithm named in the token
            issuer=ISSUER,
            leeway=LEEWAY_SECONDS,
            options={"require": REQUIRED_CLAIMS},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    if claims.get("typ") != expected_type:
        raise TokenError(f"Expected a {expected_type} token.")
    try:
        uuid.UUID(claims["sub"])
        uuid.UUID(claims["tenant_id"])
    except (ValueError, TypeError, AttributeError) as exc:
        raise TokenError("Malformed token.") from exc
    return claims


def _base_claims(user, token_type: str, lifetime: timedelta, jti: uuid.UUID) -> dict:
    now = timezone.now()
    return {
        "typ": token_type,
        "sub": str(user.id),
        "tenant_id": str(user.tenant_id),
        "iat": int(now.timestamp()),
        "exp": int((now + lifetime).timestamp()),
        "jti": str(jti),
        "iss": ISSUER,
    }


def issue_access_token(user) -> str:
    claims = _base_claims(user, ACCESS, settings.ACCESS_TOKEN_LIFETIME, uuid.uuid4())
    claims["role"] = user.role
    # What the role may do (decision 0033), so other services (chat) check permissions too.
    # A change reaches them at the next refresh (access tokens live 15 minutes).
    from roles import services as access

    claims["perms"] = sorted(access.permissions_of(user))
    return _encode(claims)


# ---------------------------------------------------------------------
# Refresh tokens (database rows, so they can be revoked)
# Every function below must run as the user's tenant (RLS).
# ---------------------------------------------------------------------
def issue_token_pair(user, family_id: uuid.UUID | None = None) -> TokenPair:
    """New access + refresh token. A new login starts a new family."""
    from accounts.models import RefreshToken

    row = RefreshToken.objects.create(
        tenant_id=user.tenant_id,
        user=user,
        family_id=family_id or uuid.uuid4(),
        expires_at=timezone.now() + settings.REFRESH_TOKEN_LIFETIME,
    )
    refresh = _encode(_base_claims(user, REFRESH, settings.REFRESH_TOKEN_LIFETIME, row.id))
    return TokenPair(access=issue_access_token(user), refresh=refresh)


def rotate_refresh_token(claims: dict) -> tuple[object, TokenPair]:
    """Exchange a valid refresh token for a new pair; detect reuse of old tokens."""
    from accounts.models import RefreshToken

    row = (
        RefreshToken.objects.select_for_update()
        .select_related("user", "user__tenant")
        .filter(id=claims["jti"], user_id=claims["sub"])
        .first()
    )
    if row is None:
        raise TokenError("Unknown refresh token.")
    now = timezone.now()
    if row.revoked_at is not None:
        # An old token used again: treat the whole login as compromised
        revoke_family(row.family_id, now)
        raise RefreshTokenReused("Refresh token was already used.", user_id=row.user_id)
    if row.expires_at <= now:
        raise TokenError("Refresh token expired.")
    if not is_allowed_to_log_in(row.user):
        raise TokenError("User or tenant is not active.")

    pair = issue_token_pair(row.user, family_id=row.family_id)
    new_jti = decode_token(pair.refresh, REFRESH)["jti"]
    row.revoked_at = now
    row.replaced_by = new_jti
    row.save(update_fields=["revoked_at", "replaced_by"])
    return row.user, pair


def revoke_family(family_id: uuid.UUID, when: datetime | None = None) -> int:
    from accounts.models import RefreshToken

    return RefreshToken.objects.filter(family_id=family_id, revoked_at__isnull=True).update(
        revoked_at=when or timezone.now()
    )


def revoke_all_for_user(user) -> int:
    """Log a user out everywhere (e.g. when they are deactivated)."""
    from accounts.models import RefreshToken

    return RefreshToken.objects.filter(user=user, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )


def is_allowed_to_log_in(user) -> bool:
    from tenants.models import Tenant

    return user.is_active and user.tenant.status == Tenant.Status.ACTIVE
