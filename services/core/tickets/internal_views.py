"""Internal ticket endpoints for chat-service (B22 <-> B23 / B24), docs/openapi/core.yaml.

POST /internal/v1/tickets                  open a ticket for a conversation (escalation)
PUT  /internal/v1/tickets/{id}/suggestion  store the AI summary and suggested reply

Only chat-service may call these, with a service token (X-Service-Token, B04) that
carries the tenant; the tenant becomes the current one, so Row-Level Security applies
here too. User logins are not accepted.
"""

from django.db import IntegrityError, transaction
from drf_spectacular.utils import extend_schema
from query_types import services as query_types
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from audit.record import record
from platform_common.tenancy.service_token import ServiceIdentity, ServiceTokenAuthentication
from tickets import events, routing
from tickets.models import Ticket, TicketEvent
from tickets.privacy import safe_text
from tickets.serializers import InternalCreateSerializer, SuggestionSerializer, TicketSerializer
from tickets.views import get_ticket

# Escalation rules (B23) and the AI summary (B24) both run in chat-service
ALLOWED_CALLERS = frozenset({"chat-service"})


class IsChatService(BasePermission):
    """A valid service token from chat-service, for one tenant."""

    message = "Only chat-service may call this endpoint."

    def has_permission(self, request, view) -> bool:
        caller = request.user
        return (
            isinstance(caller, ServiceIdentity)
            and caller.service in ALLOWED_CALLERS
            and caller.tenant_id is not None
        )


class InternalView(GenericAPIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsChatService]


def _unresolved_ticket(conversation_id) -> Ticket | None:
    return (
        Ticket.objects.select_related("assignee", "query_type")
        .filter(conversation_id=conversation_id)
        .exclude(status=Ticket.Status.RESOLVED)
        .first()
    )


class InternalTicketCreateView(InternalView):
    serializer_class = InternalCreateSerializer

    @extend_schema(
        operation_id="internal_tickets_create",
        responses={200: TicketSerializer, 201: TicketSerializer},
    )
    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # Already escalated: return that ticket (safe to retry, one ticket per conversation)
        existing = _unresolved_ticket(data["conversation_id"])
        if existing is not None:
            return Response(TicketSerializer(existing).data, status=status.HTTP_200_OK)

        query_type = query_types.type_or_general(data["query_type_id"])
        question = safe_text(data["question"] or None)
        try:
            # Two escalation rules at the same moment: the database rule lets one win
            with transaction.atomic():
                ticket = Ticket.objects.create(
                    tenant_id=request.user.tenant_id,
                    conversation_id=data["conversation_id"],
                    reason=data["reason"],
                    priority=data["priority"],
                    query_type=query_type,
                    question=question,
                )
        except IntegrityError:
            existing = _unresolved_ticket(data["conversation_id"])
            return Response(TicketSerializer(existing).data, status=status.HTTP_200_OK)

        events.record(ticket, TicketEvent.Type.CREATED, request.user)
        # Decision 0035: straight to an available specialist of the type, or it waits. The
        # answer's assignee tells chat-service what to show ("X has joined" / "busy").
        routing.route(ticket)
        record(
            request,
            "ticket.created",
            target=("ticket", ticket.id),
            metadata={
                "reason": ticket.reason,
                "priority": ticket.priority,
                "query_type_id": str(query_type.id),
                "assignee_id": str(ticket.assignee_id) if ticket.assignee_id else None,
            },
        )
        return Response(TicketSerializer(ticket).data, status=status.HTTP_201_CREATED)


class InternalSuggestionView(InternalView):
    serializer_class = SuggestionSerializer

    @extend_schema(operation_id="internal_tickets_suggestion", responses={200: TicketSerializer})
    def put(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        ticket = get_ticket(id, for_update=True)
        # Stored after the privacy layers, like agent replies (found by B33): the AI's
        # summary can quote the end user's email or phone number
        ticket.summary = safe_text(serializer.validated_data["summary"])
        ticket.suggested_reply = safe_text(serializer.validated_data["suggested_reply"])  # or None
        ticket.save(update_fields=["summary", "suggested_reply", "updated_at"])
        events.record(ticket, TicketEvent.Type.SUGGESTION_ADDED, request.user)
        return Response(TicketSerializer(ticket).data)
