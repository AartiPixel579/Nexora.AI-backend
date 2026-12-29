"""Query types (decision 0035), as in docs/openapi/core.yaml.

GET    /v1/query-types         owner, admin, agent   all types, "General" first
POST   /v1/query-types         owner, admin          add (at most 20)
PATCH  /v1/query-types/{id}    owner, admin          change (specialist_ids replaces the list)
DELETE /v1/query-types/{id}    owner, admin          delete; not "General"; open tickets move
                                                     to "General" and are routed again
GET    /v1/query-types/specialist-choices   query_types.manage   who can be a specialist:
                                    active teammates whose role has handoff.specialist (0033)
GET    /internal/v1/query-types   chat-service       for sorting handed-over questions
"""

from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response
from roles import services as access

from accounts.models import User
from accounts.permissions import HasPermission
from audit.record import record
from platform_common.errors import Conflict
from platform_common.tenancy.context import require_current_tenant
from query_types import services
from query_types.models import QueryType
from query_types.serializers import (
    InternalQueryTypeSerializer,
    QueryTypeRequestSerializer,
    QueryTypeSerializer,
    SpecialistChoiceListSerializer,
    SpecialistChoiceSerializer,
    UpdateQueryTypeSerializer,
)
from tickets import routing
from tickets.internal_views import InternalView
from tickets.models import Ticket

NAME_TAKEN = "A query type with this name already exists."
NOT_SPECIALISTS = (
    "Specialists must be active teammates whose role may answer handed-over chats: {ids}."
)


def _specialists(ids) -> list[User]:
    ids = list(dict.fromkeys(ids))  # keep the order, drop repeats
    users = list(
        User.objects.filter(access.who_has("handoff.specialist"), id__in=ids, is_active=True)
    )
    missing = sorted(str(i) for i in set(ids) - {user.id for user in users})
    if missing:
        raise DRFValidationError(
            {"specialist_ids": [NOT_SPECIALISTS.format(ids=", ".join(missing))]}
        )
    return users


def _name_free(name: str, *, other_than=None) -> None:
    taken = QueryType.objects.annotate(lower=Lower("name")).filter(lower=name.lower())
    if other_than is not None:
        taken = taken.exclude(id=other_than.id)
    if taken.exists():
        raise DRFValidationError({"name": [NAME_TAKEN]})


def _save(query_type: QueryType) -> None:
    try:
        with transaction.atomic():  # the same name at the same moment
            query_type.save()
    except IntegrityError as exc:
        raise DRFValidationError({"name": [NAME_TAKEN]}) from exc


def _get(type_id) -> QueryType:
    found = services.find(type_id)
    if found is None:
        raise NotFound("Query type not found.")
    return found


def _facts(query_type: QueryType) -> dict:
    return {
        "name": query_type.name,
        "specialist_ids": sorted(str(u.id) for u in services.specialists(query_type)),
    }


class QueryTypeListView(GenericAPIView):
    serializer_class = QueryTypeRequestSerializer

    def get_permissions(self):
        if self.request.method == "GET":
            return [HasPermission.of("query_types.manage", "handoff.specialist")()]
        return [HasPermission.of("query_types.manage")()]

    @extend_schema(operation_id="query_types_list", responses={200: QueryTypeSerializer(many=True)})
    def get(self, request):
        types = services.all_types()
        return Response({"items": QueryTypeSerializer(types, many=True).data})

    @extend_schema(operation_id="query_types_create", responses={201: QueryTypeSerializer})
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        services.general()
        if QueryType.objects.count() >= services.MAX_TYPES:
            raise Conflict(f"A company can have at most {services.MAX_TYPES} query types.")
        _name_free(data["name"])
        users = _specialists(data["specialist_ids"])
        query_type = QueryType(
            tenant_id=require_current_tenant(),
            name=data["name"],
            description=data["description"],
            example=data["example"],
        )
        _save(query_type)
        services.set_specialists(query_type, users)
        record(
            request,
            "query_type.created",
            target=("query_type", query_type.id),
            metadata=_facts(query_type),
        )
        return Response(QueryTypeSerializer(query_type).data, status=status.HTTP_201_CREATED)


class QueryTypeDetailView(GenericAPIView):
    permission_classes = [HasPermission.of("query_types.manage")]
    serializer_class = UpdateQueryTypeSerializer

    @extend_schema(operation_id="query_types_update", responses={200: QueryTypeSerializer})
    def patch(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        query_type = _get(id)
        before = _facts(query_type)
        if "name" in data:
            _name_free(data["name"], other_than=query_type)
            query_type.name = data["name"]
        for field in ("description", "example"):
            if field in data:
                setattr(query_type, field, data[field])
        _save(query_type)
        if "specialist_ids" in data:
            services.set_specialists(query_type, _specialists(data["specialist_ids"]))
        record(
            request,
            "query_type.updated",
            target=("query_type", query_type.id),
            metadata={"before": before, "after": _facts(query_type)},
        )
        return Response(QueryTypeSerializer(query_type).data)

    @extend_schema(operation_id="query_types_delete", responses={204: None})
    def delete(self, request, id):
        query_type = _get(id)
        if query_type.is_general:
            raise Conflict('"General" cannot be deleted: questions that fit no type go there.')
        general = services.general()
        moved = list(
            Ticket.objects.select_for_update()
            .filter(query_type=query_type)
            .exclude(status=Ticket.Status.RESOLVED)
        )
        for ticket in moved:
            routing.move(ticket, general, by=request.user)
        facts = _facts(query_type)
        query_type.delete()
        record(
            request,
            "query_type.deleted",
            target=("query_type", id),
            metadata={**facts, "tickets_moved": len(moved)},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class InternalQueryTypeListView(InternalView):
    serializer_class = InternalQueryTypeSerializer

    @extend_schema(
        operation_id="internal_query_types_list",
        responses={200: InternalQueryTypeSerializer(many=True)},
    )
    def get(self, request):
        return Response(
            {"items": InternalQueryTypeSerializer(services.all_types(), many=True).data}
        )


class SpecialistChoicesView(GenericAPIView):
    """Who can be a specialist (decision 0033 update): active teammates whose role has
    handoff.specialist, whatever the role is called. The owner decides it per role in
    Roles and permissions, so the picker follows it."""

    permission_classes = [HasPermission.of("query_types.manage")]
    serializer_class = SpecialistChoiceSerializer

    @extend_schema(
        operation_id="query_types_specialist_choices",
        responses={200: SpecialistChoiceListSerializer},
    )
    def get(self, request):
        users = (
            User.objects.filter(access.who_has("handoff.specialist"), is_active=True)
            .select_related("custom_role")
            .order_by(Lower("name"), "id")
        )
        items = SpecialistChoiceSerializer(users, many=True).data
        return Response({"items": items})
