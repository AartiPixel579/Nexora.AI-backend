"""Role checks for DRF views (B10).

Each endpoint lists the roles allowed to call it, exactly as in the contract's
role matrix (x-roles in docs/openapi/core.yaml):

    class UserListView(APIView):
        permission_classes = [HasRole.of(*ADMINS)]

No token -> 401 not_authenticated. Valid token, wrong role -> 403 permission_denied.
"""

from rest_framework.permissions import BasePermission

from accounts.models import User

OWNER = User.Role.OWNER
ADMIN = User.Role.ADMIN
ALL_ROLES = tuple(User.Role.values)
ADMINS = (OWNER, ADMIN)


class HasRole(BasePermission):
    allowed: frozenset[str] = frozenset()
    message = "Your role does not allow this action."

    @classmethod
    def of(cls, *roles: str) -> type["HasRole"]:
        unknown = set(roles) - set(ALL_ROLES)
        if unknown:
            raise ValueError(f"Unknown roles: {sorted(unknown)}")
        return type(f"HasRole_{'_'.join(roles)}", (cls,), {"allowed": frozenset(roles)})

    def has_permission(self, request, view) -> bool:
        user = request.user
        return bool(user and user.is_authenticated and getattr(user, "role", None) in self.allowed)
