"""Roles decided by the owner (decision 0033), as in docs/openapi/core.yaml.

    GET    /v1/permissions        the tick boxes (owner)
    GET    /v1/roles              Owner, the ready-made roles and the owner's own (owner and
                                  team.manage, to give roles)
    POST   /v1/roles              a new role (owner)
    PATCH  /v1/roles/{key}        rename / change the tick boxes (owner)
    DELETE /v1/roles/{key}        a role the owner created: remove it (nobody may have it);
                                  a ready-made role: back to its defaults (owner)

Only owners manage roles; the Owner role is fixed. Each change is audited with the
permissions before and after. Permissions of hidden features (0031) are not listed and stay
as they were when a role is saved.
"""

from __future__ import annotations

import uuid

from django.db.models import Count, Q
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import ALL_ROLES, OWNER, HasRole
from audit.record import record
from config import features
from platform_common.errors import Conflict
from roles import catalogue
from roles import services as access
from roles.models import Role
from roles.serializers import (
    CreateRoleSerializer,
    PermissionSerializer,
    RoleSerializer,
    UpdateRoleSerializer,
)

ONLY_OWNERS = "Only an owner can change roles."
RESERVED_NAMES = {"owner", "admin", "knowledge editor", "handoff specialist", "agent", "viewer"}
BUILTIN_NAMES = dict(Role.Builtin.choices)


def _require_owner(request) -> None:
    if request.user.role != OWNER:
        raise PermissionDenied(ONLY_OWNERS)


def _visible(keys) -> set[str]:
    """Permissions the owner can see now (not those of hidden features)."""
    return {
        key
        for key in keys
        if catalogue.BY_KEY[key].feature is None
        or not features.hidden(catalogue.BY_KEY[key].feature)
    }


def _sorted(keys) -> list[str]:
    order = {permission.key: index for index, permission in enumerate(catalogue.PERMISSIONS)}
    return sorted((key for key in keys if key in order), key=order.__getitem__)


def _check(keys: set[str], current: set[str]) -> set[str]:
    """The permissions to save: the visible ones sent, plus hidden ones kept as they were."""
    hidden_kept = current - _visible(current)
    wanted = _visible(keys) | hidden_kept
    missing = catalogue.missing_needs(wanted)
    if missing:
        texts = [
            f"{catalogue.BY_KEY[key].label} needs: "
            + ", ".join(catalogue.BY_KEY[need].label for need in needs)
            for key, needs in missing.items()
        ]
        raise DRFValidationError({"permissions": texts})
    return wanted


def _check_name(name: str, role: Role | None = None) -> str:
    if name.casefold() in RESERVED_NAMES:
        raise DRFValidationError({"name": ["This name is used by a ready-made role."]})
    taken = Role.objects.filter(name__iexact=name)
    if role is not None:
        taken = taken.exclude(id=role.id)
    if taken.exists():
        raise DRFValidationError({"name": ["A role with this name already exists."]})
    return name


def _people() -> dict[str, int]:
    counts = (
        User.objects.filter(is_active=True).values("role", "custom_role_id").annotate(n=Count("id"))
    )
    people: dict[str, int] = {}
    for row in counts:
        key = str(row["custom_role_id"]) if row["role"] == User.Role.CUSTOM else row["role"]
        people[key] = people.get(key, 0) + row["n"]
    return people


def _all_roles() -> list[dict]:
    people = _people()
    saved = {role.builtin: role for role in Role.objects.filter(builtin__isnull=False)}
    rows = [
        {
            "key": OWNER,
            "id": None,
            "name": "Owner",
            "kind": "owner",
            "permissions": _sorted(_visible(catalogue.ALL)),
            "is_default": True,
            "people": people.get(OWNER, 0),
        }
    ]
    for builtin in catalogue.EDITABLE_BUILTINS:
        if builtin == "agent" and not features.role_available("agent"):
            continue
        row = saved.get(builtin)
        keys = row.permissions if row is not None else catalogue.DEFAULTS[builtin]
        rows.append(
            {
                "key": builtin,
                "id": row.id if row is not None else None,
                "name": BUILTIN_NAMES[builtin],
                "kind": "builtin",
                "permissions": _sorted(_visible(keys)),
                "is_default": row is None
                or set(row.permissions) == set(catalogue.DEFAULTS[builtin]),
                "people": people.get(builtin, 0),
            }
        )
    for role in Role.objects.filter(builtin__isnull=True).order_by("created_at", "id"):
        rows.append(
            {
                "key": str(role.id),
                "id": role.id,
                "name": role.name,
                "kind": "custom",
                "permissions": _sorted(_visible(role.permissions)),
                "is_default": False,
                "people": people.get(str(role.id), 0),
            }
        )
    return rows


def _one(key: str) -> dict:
    for row in _all_roles():
        if row["key"] == key:
            return row
    raise NotFound("Role not found.")


def _custom(key: str) -> Role | None:
    try:
        role_id = uuid.UUID(key)
    except ValueError:
        return None
    role = Role.objects.select_for_update().filter(id=role_id, builtin__isnull=True).first()
    if role is None:
        raise NotFound("Role not found.")
    return role


class PermissionListView(GenericAPIView):
    permission_classes = [HasRole.of(*ALL_ROLES)]
    serializer_class = PermissionSerializer

    @extend_schema(
        operation_id="permissions_list", responses={200: PermissionSerializer(many=True)}
    )
    def get(self, request):
        _require_owner(request)
        shown = _visible(catalogue.ALL)
        items = [
            {"key": p.key, "group": p.group, "label": p.label, "needs": list(p.needs)}
            for p in catalogue.PERMISSIONS
            if p.key in shown
        ]
        return Response({"items": items})


class RoleListView(GenericAPIView):
    permission_classes = [HasRole.of(*ALL_ROLES)]
    serializer_class = RoleSerializer

    @extend_schema(operation_id="roles_list", responses={200: RoleSerializer(many=True)})
    def get(self, request):
        if request.user.role != OWNER and not access.has(request.user, "team.manage"):
            raise PermissionDenied("Your role does not allow this action.")
        return Response({"items": RoleSerializer(_all_roles(), many=True).data})

    @extend_schema(
        operation_id="roles_create", request=CreateRoleSerializer, responses={201: RoleSerializer}
    )
    def post(self, request):
        _require_owner(request)
        serializer = CreateRoleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if Role.objects.filter(builtin__isnull=True).count() >= access.MAX_ROLES:
            raise Conflict(f"A company can have at most {access.MAX_ROLES} roles of its own.")
        name = _check_name(data["name"])
        keys = _check(data["permissions"], set())
        role = Role.objects.create(
            tenant=request.user.tenant,
            name=name,
            permissions=_sorted(keys),
            created_by=request.user,
            updated_by=request.user,
        )
        record(
            request,
            "role.created",
            target=("role", role.id),
            metadata={"name": name, "permissions": _sorted(keys)},
        )
        return Response(RoleSerializer(_one(str(role.id))).data, status=status.HTTP_201_CREATED)


class RoleDetailView(GenericAPIView):
    permission_classes = [HasRole.of(*ALL_ROLES)]
    serializer_class = RoleSerializer

    @extend_schema(
        operation_id="roles_update", request=UpdateRoleSerializer, responses={200: RoleSerializer}
    )
    def patch(self, request, key):
        _require_owner(request)
        if key == OWNER:
            raise Conflict("The Owner role always has every permission.")
        serializer = UpdateRoleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if key in catalogue.EDITABLE_BUILTINS:
            if "name" in data and data["name"] != BUILTIN_NAMES[key]:
                raise DRFValidationError({"name": ["Ready-made roles keep their name."]})
            role = Role.objects.select_for_update().filter(builtin=key).first()
            before = set(role.permissions) if role is not None else set(catalogue.DEFAULTS[key])
            if role is None:
                role = Role(
                    tenant=request.user.tenant,
                    builtin=key,
                    name=BUILTIN_NAMES[key],
                    created_by=request.user,
                )
            target_key = key
        else:
            role = _custom(key)
            if role is None:
                raise NotFound("Role not found.")
            before = set(role.permissions)
            if "name" in data:
                role.name = _check_name(data["name"], role)
            target_key = str(role.id)

        after = _check(data["permissions"], before) if "permissions" in data else before
        role.permissions = _sorted(after)
        role.updated_by = request.user
        role.save()
        record(
            request,
            "role.updated",
            target=("role", role.id),
            metadata={
                "name": role.name,
                "permissions_before": _sorted(before),
                "permissions_after": _sorted(after),
            },
        )
        return Response(RoleSerializer(_one(target_key)).data)

    @extend_schema(operation_id="roles_delete", responses={204: None})
    def delete(self, request, key):
        _require_owner(request)
        if key == OWNER:
            raise Conflict("The Owner role cannot be removed.")
        if key in catalogue.EDITABLE_BUILTINS:
            role = Role.objects.select_for_update().filter(builtin=key).first()
            if role is not None:
                before = _sorted(role.permissions)
                role.delete()
                record(
                    request,
                    "role.reset",
                    target=("role", role.id),
                    metadata={"name": role.name, "permissions_before": before},
                )
            return Response(status=status.HTTP_204_NO_CONTENT)
        role = _custom(key)
        if role is None:
            raise NotFound("Role not found.")
        if User.objects.filter(Q(custom_role=role)).exists():
            raise Conflict("Give the people with this role another role first.")
        record(
            request,
            "role.deleted",
            target=("role", role.id),
            metadata={"name": role.name, "permissions_before": _sorted(role.permissions)},
        )
        role.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
