"""Dashboard login for DRF: "Authorization: Bearer <access token>" (B10).

For every request with a valid access token:
1. check the token (signature, expiry, type),
2. set the token's tenant as the current tenant -> Row-Level Security now
   shows only this tenant's rows (platform-common's middleware clears it
   again after the request),
3. load the user UNDER RLS and check they and their company are still active.

The user's role is read from the database, not from the token, so a role
change or a deactivation takes effect immediately.
"""

from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from accounts.models import User
from accounts.tokens import ACCESS, TokenError, decode_token, is_allowed_to_log_in
from platform_common.tenancy.context import set_current_tenant

KEYWORD = b"bearer"
AUTHENTICATE_HEADER = 'Bearer realm="api"'


class JWTAuthentication(BaseAuthentication):
    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != KEYWORD:
            return None  # no user token: other authentication may apply, else 401
        if len(parts) != 2:
            raise AuthenticationFailed("Invalid Authorization header.")

        try:
            claims = decode_token(parts[1].decode("ascii"), ACCESS)
        except (TokenError, UnicodeDecodeError) as exc:
            raise AuthenticationFailed("Invalid or expired token.") from exc

        set_current_tenant(claims["tenant_id"])
        user = User.objects.select_related("tenant").filter(id=claims["sub"]).first()
        if user is None or not is_allowed_to_log_in(user):
            raise AuthenticationFailed("Invalid or expired token.")
        return user, claims

    def authenticate_header(self, request):
        # Makes DRF answer 401 (not 403) when the token is missing or invalid
        return AUTHENTICATE_HEADER
