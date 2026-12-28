"""Audit log endpoints (B29), as in docs/openapi/core.yaml.

    GET  /v1/audit-logs            owner, admin. Filters: actor_id, action, from, to. Paged,
                                   newest first. Viewing the log is itself logged.
    POST /internal/v1/audit-events any service with a tenant in its token: up to 100
                                   events per call -> 202 {"accepted": n}

Row-Level Security: both only ever see or write the caller's own tenant.
"""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from accounts.permissions import HasPermission
from audit.models import AuditEvent
from audit.privacy import safe_metadata
from audit.record import record
from audit.serializers import (
    AuditEventSerializer,
    AuditEventsRequestSerializer,
    AuditFilterSerializer,
    EventsAcceptedSerializer,
)
from platform_common.pagination import PagePagination
from platform_common.tenancy.service_token import ServiceIdentity, ServiceTokenAuthentication


class AuditLogView(GenericAPIView):
    permission_classes = [HasPermission.of("audit.view")]
    serializer_class = AuditEventSerializer
    pagination_class = PagePagination

    @extend_schema(
        operation_id="audit_logs_list",
        parameters=[
            OpenApiParameter("actor_id", str),
            OpenApiParameter("action", str),
            OpenApiParameter("from", str, description="date-time"),
            OpenApiParameter("to", str, description="date-time"),
        ],
        responses={200: AuditEventSerializer(many=True)},
    )
    def get(self, request):
        query = request.query_params
        filters = AuditFilterSerializer(
            data={
                key: query[name]
                for key, name in (
                    ("actor_id", "actor_id"),
                    ("action", "action"),
                    ("from_", "from"),
                    ("to", "to"),
                )
                if name in query
            }
        )
        filters.is_valid(raise_exception=True)
        wanted = filters.validated_data

        # No tenant filter needed: Row-Level Security only returns this tenant's events
        events = AuditEvent.objects.all()
        if "actor_id" in wanted:
            events = events.filter(actor_id=wanted["actor_id"])
        if "action" in wanted:
            events = events.filter(action=wanted["action"])
        if "from_" in wanted:
            events = events.filter(occurred_at__gte=wanted["from_"])
        if "to" in wanted:
            events = events.filter(occurred_at__lt=wanted["to"])
        page = list(self.paginate_queryset(events.order_by("-occurred_at", "-id")))
        # Looking at the log is data access too (B29). Recorded after reading, so the
        # page shows the log as it was when opened (the view shows up next time).
        record(request, "audit_log.viewed", metadata={"filters": sorted(query.keys())})
        return self.get_paginated_response(AuditEventSerializer(page, many=True).data)


class IsServiceWithTenant(BasePermission):
    """Any of our services, for one tenant (the events are written as that tenant)."""

    message = "A service token with a tenant is needed."

    def has_permission(self, request, view) -> bool:
        caller = request.user
        return isinstance(caller, ServiceIdentity) and caller.tenant_id is not None


class InternalAuditEventsView(GenericAPIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsServiceWithTenant]
    serializer_class = AuditEventsRequestSerializer

    @extend_schema(
        operation_id="internal_audit_events",
        responses={202: EventsAcceptedSerializer},
    )
    def post(self, request):
        serializer = AuditEventsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        caller = request.user
        now = timezone.now()

        events = [
            AuditEvent(
                tenant_id=caller.tenant_id,
                action=item["action"],
                actor_type=item["actor"]["type"],
                actor_id=item["actor"]["id"],
                target_type=(item.get("target") or {}).get("type"),
                target_id=(item.get("target") or {}).get("id"),
                # A clock far ahead would put an event above everything else
                occurred_at=min(item["occurred_at"], now),
                request_id=item.get("request_id"),
                source=caller.service,
                # Other services' metadata passes the privacy layers (B17)
                metadata=safe_metadata(item.get("metadata") or {}),
            )
            for item in serializer.validated_data["events"]
        ]
        AuditEvent.objects.bulk_create(events)
        return Response({"accepted": len(events)}, status=status.HTTP_202_ACCEPTED)
