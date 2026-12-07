"""Which endpoints accept API keys (B11).

The contract says per endpoint which logins it accepts ("security" in core.yaml). Where a
secret key is allowed, combine it with the user roles:

    permission_classes = [HasRole.of(*READERS) | IsSecretKey]
"""

from rest_framework.permissions import BasePermission

from api_keys.authentication import ApiKeyIdentity
from api_keys.models import ApiKey


class IsSecretKey(BasePermission):
    message = "A secret API key cannot do this."

    def has_permission(self, request, view) -> bool:
        caller = request.user
        return isinstance(caller, ApiKeyIdentity) and caller.type == ApiKey.Type.SECRET


class IsPublishableKey(BasePermission):
    message = "A publishable key cannot do this."

    def has_permission(self, request, view) -> bool:
        caller = request.user
        return isinstance(caller, ApiKeyIdentity) and caller.type == ApiKey.Type.PUBLISHABLE
