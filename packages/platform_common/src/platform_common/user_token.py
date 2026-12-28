"""Dashboard login tokens, checked in every service (decision 0023; tokens: 0016).

core-service creates the access token at login (B10); every other service (forms, chat,
voice) checks it here, without asking core:

    from platform_common.user_token import ADMINS, HasRole, UserTokenAuthentication

    class TemplateListView(APIView):
        authentication_classes = [UserTokenAuthentication]
        permission_classes = [HasRole.of(*ADMINS)]

Token (0016): JWT, HS256, signed with JWT_SECRET_KEY; claims typ=access, sub (user id),
tenant_id, role, iat, exp, jti, iss=nexora-core; 15 minutes.

Temporary passwords (decision 0029): while an owner/admin-chosen password is not yet
replaced, core adds "pwd_change": true to the access token. Every service refuses such a
token with 403 "Choose your own password first." - the same answer as core - so forms and
chat cannot be used before the user chose their own password. Normal tokens have no claim.

The role comes from the TOKEN here (core reads it from its database): a role change or a
deactivation reaches the other services within the token's lifetime (decision 0023, point 2).
Endpoints that show real sensitive values must also ask core every time (point 3).

Django settings used: JWT_SECRET_KEY (at least 32 characters).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import timedelta

import jwt
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework import authentication, exceptions
from rest_framework.permissions import BasePermission

from platform_common.tenancy.context import set_current_tenant

ALGORITHM = "HS256"
ISSUER = "nexora-core"
ACCESS = "access"
LEEWAY_SECONDS = 10
MIN_SECRET_LENGTH = 32
MAX_LIFETIME_SECONDS = 3600  # core uses 15 minutes; anything above an hour is refused
REQUIRED_CLAIMS = ["typ", "sub", "tenant_id", "role", "iat", "exp", "jti", "iss"]

# The roles of 0016 (core's User.Role), and "custom": a role the owner created (0033)
OWNER, ADMIN, KNOWLEDGE_EDITOR, AGENT, VIEWER, CUSTOM = (
    "owner", "admin", "knowledge_editor", "agent", "viewer", "custom",
)  # fmt: skip
ALL_ROLES = (OWNER, ADMIN, KNOWLEDGE_EDITOR, AGENT, VIEWER, CUSTOM)
PERMISSIONS_CLAIM = "perms"  # what the role may do (decision 0033)
ADMINS = (OWNER, ADMIN)

PASSWORD_CHANGE_CLAIM = "pwd_change"
PASSWORD_CHANGE_REQUIRED = "Choose your own password first."  # core's text (0029)

AUTHENTICATE_HEADER = 'Bearer realm="api"'
KEYWORD = b"bearer"


class UserTokenError(Exception):
    """The access token is missing, invalid, expired or not an access token."""


@dataclass(frozen=True)
class DashboardUser:
    """Who is logged in, taken from a valid access token (request.user in DRF views)."""

    id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    token_id: str  # jti
    expires_at: int  # exp, seconds since 1970
    must_change_password: bool = False  # "pwd_change" (0029): refused by the authentication
    # "perms" (decision 0033); None for tokens from before it (then the role decides)
    permissions: frozenset[str] | None = None

    def can(self, permission: str, *, roles_before: tuple[str, ...] = ()) -> bool:
        """The role has this permission. Tokens without "perms" (issued before 0033) fall
        back to the fixed roles that had it (roles_before)."""
        if self.permissions is not None:
            return permission in self.permissions
        return self.role in roles_before

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_anonymous(self) -> bool:
        return False


def _secret() -> str:
    secret = getattr(settings, "JWT_SECRET_KEY", "") or ""
    if len(secret) < MIN_SECRET_LENGTH:
        raise ImproperlyConfigured(
            f"JWT_SECRET_KEY must be set and at least {MIN_SECRET_LENGTH} characters long."
        )
    return secret


def create_access_token(
    user_id: uuid.UUID | str,
    tenant_id: uuid.UUID | str,
    role: str,
    *,
    lifetime: timedelta = timedelta(minutes=15),
    must_change_password: bool = False,
    permissions: list[str] | None = None,
) -> str:
    """An access token as core creates it at login. Only core-service issues tokens for
    users (0023, point 5); other services use this in their tests. must_change_password adds
    the "pwd_change" claim, as core does for temporary passwords (0029)."""
    if role not in ALL_ROLES:
        raise ValueError(f"Unknown role {role!r}")
    now = int(time.time())
    claims = {
        "typ": ACCESS,
        "sub": str(uuid.UUID(str(user_id))),
        "tenant_id": str(uuid.UUID(str(tenant_id))),
        "role": role,
        "iat": now,
        "exp": now + int(lifetime.total_seconds()),
        "jti": str(uuid.uuid4()),
        "iss": ISSUER,
    }
    if must_change_password:
        claims[PASSWORD_CHANGE_CLAIM] = True
    if permissions is not None:
        claims[PERMISSIONS_CLAIM] = sorted(permissions)
    return jwt.encode(claims, _secret(), algorithm=ALGORITHM)


def verify_access_token(token: str | None) -> DashboardUser:
    """Check an access token and return who is logged in, or raise UserTokenError."""
    if not token or not isinstance(token, str):
        raise UserTokenError("Access token is missing.")
    try:
        claims = jwt.decode(
            token,
            _secret(),
            algorithms=[ALGORITHM],  # never the algorithm named in the token ("none" etc.)
            issuer=ISSUER,
            leeway=LEEWAY_SECONDS,
            options={"require": REQUIRED_CLAIMS},
        )
    except jwt.ExpiredSignatureError as exc:
        raise UserTokenError("Access token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise UserTokenError("Access token is invalid.") from exc

    if claims["typ"] != ACCESS:
        raise UserTokenError("Not an access token.")  # e.g. a refresh token
    if claims["role"] not in ALL_ROLES:
        raise UserTokenError("Access token has an unknown role.")
    if not isinstance(claims["exp"], int) or not isinstance(claims["iat"], int):
        raise UserTokenError("Access token is invalid.")
    if claims["exp"] - claims["iat"] > MAX_LIFETIME_SECONDS:
        raise UserTokenError("Access token lives too long.")
    must_change = claims.get(PASSWORD_CHANGE_CLAIM, False)
    if not isinstance(must_change, bool):  # only ever the JSON value true when present
        raise UserTokenError("Access token is invalid.")
    perms = claims.get(PERMISSIONS_CLAIM)
    if perms is not None and (
        not isinstance(perms, list) or not all(isinstance(item, str) for item in perms)
    ):
        raise UserTokenError("Access token is invalid.")
    try:
        user_id = uuid.UUID(str(claims["sub"]))
        tenant_id = uuid.UUID(str(claims["tenant_id"]))
    except (TypeError, ValueError) as exc:
        raise UserTokenError("Access token is invalid.") from exc

    return DashboardUser(
        id=user_id,
        tenant_id=tenant_id,
        role=claims["role"],
        token_id=str(claims["jti"]),
        expires_at=claims["exp"],
        must_change_password=must_change is True,
        permissions=frozenset(perms) if perms is not None else None,
    )


class UserTokenAuthentication(authentication.BaseAuthentication):
    """DRF authentication: "Authorization: Bearer <access token>".

    - No Bearer header: returns None (another authentication class may apply; else 401).
    - Invalid or expired token: 401 not_authenticated (one message, no details).
    - Valid token of a user who must still choose their own password ("pwd_change", 0029):
      403 permission_denied "Choose your own password first." on every endpoint.
    - Valid token: request.user = DashboardUser, and the token's tenant becomes the current
      tenant for this request (Row-Level Security; the middleware clears it afterwards).
    """

    def authenticate(self, request):
        parts = authentication.get_authorization_header(request).split()
        if not parts or parts[0].lower() != KEYWORD:
            return None
        if len(parts) != 2:
            raise exceptions.AuthenticationFailed("Invalid Authorization header.")
        try:
            user = verify_access_token(parts[1].decode("ascii"))
        except (UserTokenError, UnicodeDecodeError) as exc:
            raise exceptions.AuthenticationFailed("Invalid or expired token.") from exc
        if user.must_change_password:
            raise exceptions.PermissionDenied(PASSWORD_CHANGE_REQUIRED)
        set_current_tenant(user.tenant_id)
        return (user, user)

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) when the token is missing or invalid
        return AUTHENTICATE_HEADER


class HasRole(BasePermission):
    """Roles per endpoint, from the contract's role matrix (x-roles):

        permission_classes = [HasRole.of(OWNER, ADMIN)]

    No login -> 401 (from the authentication); logged in with another role -> 403.
    """

    allowed: frozenset[str] = frozenset()
    message = "Your role does not allow this action."

    @classmethod
    def of(cls, *roles: str) -> type[HasRole]:
        unknown = set(roles) - set(ALL_ROLES)
        if unknown or not roles:
            raise ValueError(f"Unknown or no roles: {sorted(unknown)}")
        return type(f"HasRole_{'_'.join(roles)}", (cls,), {"allowed": frozenset(roles)})

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(user and user.is_authenticated and getattr(user, "role", None) in self.allowed)
