"""Query types and who answers them (decision 0035).

- general(): the company's "General" type, created on first use for companies from before
  0035 (and at sign-up for new ones).
- answerers(): who may answer a type's questions: its active specialists, or - for "General"
  while it has none - the company's active owners.
- types_of(): the types a user answers (their Handoff inbox).
All of it runs in the caller's tenant transaction (Row-Level Security).
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from roles import services as access

from accounts.models import User
from platform_common.tenancy.context import require_current_tenant
from query_types.models import QueryType, QueryTypeSpecialist

# Specialists read conversations, which only owners and agents may (chat.yaml)
SPECIALIST_ROLES = (User.Role.OWNER, User.Role.AGENT)
MAX_TYPES = 20
GENERAL_NAME = "General"
GENERAL_DESCRIPTION = "Questions that fit no other type."


def general() -> QueryType:
    tenant_id = require_current_tenant()
    found = QueryType.objects.filter(is_general=True).first()
    if found is not None:
        return found
    try:
        with transaction.atomic():  # two requests at the same moment: one wins
            return QueryType.objects.create(
                tenant_id=tenant_id,
                name=GENERAL_NAME,
                description=GENERAL_DESCRIPTION,
                is_general=True,
            )
    except IntegrityError:
        found = QueryType.objects.filter(is_general=True).first()
        if found is not None:
            return found
        raise  # a type the company called "General" itself: keep the database's answer


def all_types() -> list[QueryType]:
    general()
    return list(QueryType.objects.all())


def find(type_id) -> QueryType | None:
    if type_id is None:
        return None
    return QueryType.objects.filter(id=type_id).first()


def type_or_general(type_id) -> QueryType:
    """The chosen type; unknown or none -> "General" (decision 0035)."""
    return find(type_id) or general()


def specialists(query_type: QueryType) -> list[User]:
    """The ticked specialists who can still answer (active, owner or agent)."""
    ids = QueryTypeSpecialist.objects.filter(query_type=query_type).values("user_id")
    return list(
        User.objects.filter(
            access.who_has("handoff.specialist"), id__in=ids, is_active=True
        ).order_by("name", "id")
    )


def answerers(query_type: QueryType) -> list[User]:
    found = specialists(query_type)
    if found or not query_type.is_general:
        return found
    return list(User.objects.filter(is_active=True, role=User.Role.OWNER).order_by("name", "id"))


def types_of(user: User) -> list:
    """Ids of the types this user answers ("General" too for owners while it has nobody)."""
    if not access.has(user, "handoff.specialist"):
        return []
    ids = set(QueryTypeSpecialist.objects.filter(user=user).values_list("query_type_id", flat=True))
    if user.role == User.Role.OWNER:
        gen = general()
        if not specialists(gen):
            ids.add(gen.id)
    return list(ids)


def set_specialists(query_type: QueryType, users: list[User]) -> None:
    QueryTypeSpecialist.objects.filter(query_type=query_type).delete()
    QueryTypeSpecialist.objects.bulk_create(
        QueryTypeSpecialist(tenant_id=query_type.tenant_id, query_type=query_type, user=user)
        for user in users
    )
