"""Role checks for DRF views (B10).

Each endpoint lists the roles allowed to call it, exactly as in the contract's
role matrix (x-roles in docs/openapi/core.yaml):

    class UserListView(APIView):
        permission_classes = [HasRole.of(*ADMINS)]

No token -> 401 not_authenticated. Valid token, wrong role -> 403 permission_denied.

Since decision 0033 most endpoints ask for a permission instead (the owner decides which
role has it; the defaults are the old role lists):

    permission_classes = [HasPermission.of("api_keys.manage")]

A user whose password was chosen by an owner/admin (must_change_password) gets 403 on
everything except the views marked `allowed_before_password_change = True` (who am I,
change password, log out) until they chose their own (decision 0029).
"""

from rest_framework.exceptions import PermissionDenied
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
        allowed = bool(
            user and user.is_authenticated and getattr(user, "role", None) in self.allowed
        )
        if (
            allowed
            and getattr(user, "must_change_password", False)
            and not getattr(view, "allowed_before_password_change", False)
        ):
            raise PermissionDenied(PASSWORD_CHANGE_REQUIRED)
        return allowed


PASSWORD_CHANGE_REQUIRED = "Choose your own password first."


def _check_password_change(user, view) -> None:
    if getattr(user, "must_change_password", False) and not getattr(
        view, "allowed_before_password_change", False
    ):
        raise PermissionDenied(PASSWORD_CHANGE_REQUIRED)


class HasPermission(BasePermission):
    """The user's role has one of these permissions (decision 0033, roles.catalogue)."""

    needed: tuple[str, ...] = ()
    message = "Your role does not allow this action."

    @classmethod
    def of(cls, *permissions: str) -> type["HasPermission"]:
        from roles import catalogue

        unknown = set(permissions) - catalogue.ALL
        if unknown or not permissions:
            raise ValueError(f"Unknown permissions: {sorted(unknown)}")
        name = "_".join(p.replace(".", "_") for p in permissions)
        return type(f"HasPermission_{name}", (cls,), {"needed": tuple(permissions)})

    def has_permission(self, request, view) -> bool:
        from roles import services as roles

        user = request.user
        if not (user and user.is_authenticated and isinstance(user, User)):
            return False
        allowed = any(roles.has(user, permission) for permission in self.needed)
        if allowed:
            _check_password_change(user, view)
        return allowed
