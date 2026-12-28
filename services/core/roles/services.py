"""Who may do what (decision 0033): the permissions of a user and the company's roles.

    permissions_of(user) -> frozenset of permission keys

- Owner: every permission (and the owner-only things that are not permissions).
- A role the owner created (users.role = "custom"): the permissions ticked on it.
- A ready-made role (admin, knowledge editor, handoff specialist, viewer): the owner's
  changes if they saved any, otherwise the defaults of roles.catalogue, which are the fixed
  rights from before 0033.
Must run as the user's tenant (Row-Level Security), as every request does.
"""

from __future__ import annotations

from roles import catalogue
from roles.models import Role

OWNER = "owner"
CUSTOM = "custom"
MAX_ROLES = 20  # roles the owner created, per company
_CACHE = "_nexora_permissions"


def _shown(keys) -> frozenset[str]:
    """Known permissions only. (Hidden features keep their own checks, FeatureShown, so their
    permissions are not removed here; the roles page simply does not list them.)"""
    return frozenset(key for key in keys if key in catalogue.BY_KEY)


def builtin_permissions(builtin: str) -> frozenset[str]:
    """A ready-made role's permissions now: the owner's changes, else the defaults."""
    row = Role.objects.filter(builtin=builtin).only("permissions").first()
    keys = row.permissions if row is not None else catalogue.DEFAULTS.get(builtin, ())
    return _shown(keys)


def permissions_of(user) -> frozenset[str]:
    """The user's permissions, worked out once per request (kept on the user object)."""
    cached = getattr(user, _CACHE, None)
    if cached is not None:
        return cached
    role = getattr(user, "role", None)
    if role == OWNER:
        keys = _shown(catalogue.ALL)
    elif role == CUSTOM:
        try:
            custom = user.custom_role
        except Role.DoesNotExist:  # not visible (another tenant): nothing
            custom = None
        keys = _shown(custom.permissions) if custom is not None else frozenset()
    elif role in catalogue.DEFAULTS:
        keys = builtin_permissions(role)
    else:
        keys = frozenset()
    try:
        setattr(user, _CACHE, keys)
    except AttributeError:  # not our User object
        pass
    return keys


def has(user, permission: str) -> bool:
    return permission in permissions_of(user)


def forget(user) -> None:
    """After a role change: work the permissions out again."""
    if hasattr(user, _CACHE):
        delattr(user, _CACHE)


def who_has(permission: str):
    """A filter on users whose role has this permission (for lists such as specialists)."""
    from django.db.models import Q

    builtins = [OWNER] + [
        key for key in catalogue.DEFAULTS if permission in builtin_permissions(key)
    ]
    custom_ids = [
        role.id
        for role in Role.objects.filter(builtin__isnull=True).only("id", "permissions")
        if permission in role.permissions
    ]
    return Q(role__in=builtins) | Q(role=CUSTOM, custom_role_id__in=custom_ids)
