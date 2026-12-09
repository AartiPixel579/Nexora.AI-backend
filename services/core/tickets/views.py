"""Ticket endpoints for dashboard users (B22), as in docs/openapi/core.yaml.

Read (owner, admin, agent, viewer):  GET /v1/tickets, GET /v1/tickets/{id},
                                     GET /v1/tickets/{id}/events
Act  (owner, admin, agent):          POST /v1/tickets/{id}/assign
                                     POST /v1/tickets/{id}/replies
                                     POST /v1/tickets/{id}/resolve
                                     POST /v1/tickets/{id}/reopen

Extra rules for agents (owners and admins may do everything):
- assign: an agent may only assign the ticket to themselves (or unassign their own);
- replies, resolve, reopen: only on tickets assigned to them.

Every view runs in one database transaction (ATOMIC_REQUESTS) as the user's tenant
(Row-Level Security), so another tenant's ticket is simply "not found". Actions lock
the ticket row, so two agents acting at the same moment are handled one after the other.
"""

from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import ADMINS, HasRole
from audit.record import record
from knowledge_candidates import services as knowledge_candidates
from platform_common.errors import Conflict
from platform_common.pagination import PagePagination
from tickets import delivery, events
from tickets.models import Ticket, TicketEvent
from tickets.privacy import safe_text
from tickets.serializers import (
    AssignSerializer,
    ReopenSerializer,
    ReplySerializer,
    ResolveSerializer,
    TicketEventSerializer,
    TicketFilterSerializer,
    TicketSerializer,
)

Status = Ticket.Status
Event = TicketEvent.Type

HANDLERS = (User.Role.OWNER, User.Role.ADMIN, User.Role.AGENT)  # may act on tickets
READERS = (*HANDLERS, User.Role.VIEWER)

RESOLVED_CONFLICT = "This ticket is resolved. Reopen it first."


def get_ticket(ticket_id, *, for_update: bool = False) -> Ticket:
    tickets = Ticket.objects.select_related("assignee")
    if for_update:
        tickets = tickets.select_for_update(of=("self",))
    ticket = tickets.filter(id=ticket_id).first()
    if ticket is None:
        raise NotFound("Ticket not found.")
    return ticket


def _is_admin(user: User) -> bool:
    return user.role in ADMINS


def _require_own_ticket(user: User, ticket: Ticket) -> None:
    """Agents may only work on tickets assigned to them."""
    if not _is_admin(user) and ticket.assignee_id != user.id:
        raise PermissionDenied("Agents can only act on tickets assigned to them.")


def _ok(ticket: Ticket) -> Response:
    return Response(TicketSerializer(ticket).data)


class TicketListView(GenericAPIView):
    permission_classes = [HasRole.of(*READERS)]
    serializer_class = TicketSerializer
    pagination_class = PagePagination

    @extend_schema(
        operation_id="tickets_list",
        parameters=[
            OpenApiParameter("status", str, enum=Status.values),
            OpenApiParameter("assignee_id", str),
            OpenApiParameter("priority", str, enum=Ticket.Priority.values),
        ],
        responses={200: TicketSerializer(many=True)},
    )
    def get(self, request):
        filters = TicketFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        # No tenant filter needed: Row-Level Security only returns this tenant's tickets
        tickets = Ticket.objects.select_related("assignee").order_by("-created_at", "-id")
        for field in ("status", "priority", "assignee_id"):
            if field in filters.validated_data:
                tickets = tickets.filter(**{field: filters.validated_data[field]})
        page = self.paginate_queryset(tickets)
        return self.get_paginated_response(TicketSerializer(page, many=True).data)


class TicketDetailView(GenericAPIView):
    permission_classes = [HasRole.of(*READERS)]
    serializer_class = TicketSerializer

    @extend_schema(operation_id="tickets_get")
    def get(self, request, id):
        ticket = get_ticket(id)
        # Data access (B29): a ticket holds an end user's conversation
        record(request, "ticket.viewed", target=("ticket", ticket.id), metadata={"part": "details"})
        return _ok(ticket)


class TicketEventsView(GenericAPIView):
    permission_classes = [HasRole.of(*READERS)]
    serializer_class = TicketEventSerializer
    pagination_class = PagePagination

    @extend_schema(operation_id="tickets_events", responses={200: TicketEventSerializer(many=True)})
    def get(self, request, id):
        ticket = get_ticket(id)
        record(request, "ticket.viewed", target=("ticket", ticket.id), metadata={"part": "history"})
        page = self.paginate_queryset(ticket.events.order_by("created_at", "id"))
        return self.get_paginated_response(TicketEventSerializer(page, many=True).data)


class AssignView(GenericAPIView):
    permission_classes = [HasRole.of(*HANDLERS)]
    serializer_class = AssignSerializer

    @extend_schema(operation_id="tickets_assign", responses={200: TicketSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        assignee_id = serializer.validated_data["assignee_id"]
        user = request.user

        ticket = get_ticket(id, for_update=True)
        if ticket.status == Status.RESOLVED:
            raise Conflict(RESOLVED_CONFLICT)

        if not _is_admin(user):
            if assignee_id is not None and assignee_id != user.id:
                raise PermissionDenied("Agents can only assign tickets to themselves.")
            if assignee_id is None and ticket.assignee_id != user.id:
                raise PermissionDenied("Agents can only unassign their own tickets.")
            if assignee_id == user.id and ticket.assignee_id not in (None, user.id):
                raise PermissionDenied("This ticket is assigned to someone else.")

        if assignee_id == ticket.assignee_id:
            return _ok(ticket)  # nothing changes, nothing to record

        if assignee_id is None:
            ticket.assignee = None
            ticket.status = Status.OPEN
            ticket.save(update_fields=["assignee", "status", "updated_at"])
            events.record(ticket, Event.UNASSIGNED, user)
            record(request, "ticket.unassigned", target=("ticket", ticket.id))
            return _ok(ticket)

        # Row-Level Security: only users of this tenant can be found
        assignee = User.objects.filter(id=assignee_id, is_active=True, role__in=HANDLERS).first()
        if assignee is None:
            raise DRFValidationError(
                {"assignee_id": ["No active owner, admin or agent of this company has this ID."]}
            )
        ticket.assignee = assignee
        ticket.status = Status.ASSIGNED
        ticket.save(update_fields=["assignee", "status", "updated_at"])
        events.record(ticket, Event.ASSIGNED, user, {"assignee_id": str(assignee.id)})
        record(
            request,
            "ticket.assigned",
            target=("ticket", ticket.id),
            metadata={"assignee_id": str(assignee.id)},
        )
        return _ok(ticket)


class ReplyView(GenericAPIView):
    permission_classes = [HasRole.of(*HANDLERS)]
    serializer_class = ReplySerializer

    @extend_schema(operation_id="tickets_reply", responses={201: TicketEventSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ticket = get_ticket(id, for_update=True)
        if ticket.status == Status.RESOLVED:
            raise Conflict(RESOLVED_CONFLICT)
        _require_own_ticket(request.user, ticket)

        # 1. Deliver the real text to the user (raises if that fails: nothing recorded)
        delivery.deliver_reply(ticket, data["message"], request.user)
        # 2. Keep a privacy-protected copy in the history
        event = events.record(
            ticket,
            Event.REPLY_SENT,
            request.user,
            {"message": safe_text(data["message"]), "used_suggestion": data["used_suggestion"]},
        )
        ticket.save(update_fields=["updated_at"])
        record(
            request,
            "ticket.replied",
            target=("ticket", ticket.id),
            metadata={"used_suggestion": data["used_suggestion"]},
        )
        return Response(TicketEventSerializer(event).data, status=status.HTTP_201_CREATED)


class ResolveView(GenericAPIView):
    permission_classes = [HasRole.of(*HANDLERS)]
    serializer_class = ResolveSerializer

    @extend_schema(operation_id="tickets_resolve", responses={200: TicketSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ticket = get_ticket(id, for_update=True)
        if ticket.status == Status.RESOLVED:
            raise Conflict("This ticket is already resolved.")
        _require_own_ticket(request.user, ticket)

        ticket.status = Status.RESOLVED
        ticket.resolved_at = timezone.now()
        ticket.save(update_fields=["status", "resolved_at", "updated_at"])
        # B25 reads offer_as_knowledge / case_specific from this event to create a
        # knowledge candidate (an answer that only fits this case is never offered)
        events.record(
            ticket,
            Event.RESOLVED,
            request.user,
            {
                "note": safe_text(data.get("note") or None),
                "offer_as_knowledge": data["offer_as_knowledge"],
                "case_specific": data["case_specific"],
            },
        )
        # Offer the agent's answer as knowledge (B25). An answer that only fits this one
        # case is never offered; the candidate waits for a knowledge editor's review.
        if data["offer_as_knowledge"] and not data["case_specific"]:
            knowledge_candidates.offer_from_ticket(ticket)
        record(
            request,
            "ticket.resolved",
            target=("ticket", ticket.id),
            metadata={
                "offer_as_knowledge": data["offer_as_knowledge"],
                "case_specific": data["case_specific"],
            },
        )
        return _ok(ticket)


class ReopenView(GenericAPIView):
    permission_classes = [HasRole.of(*HANDLERS)]
    serializer_class = ReopenSerializer

    @extend_schema(operation_id="tickets_reopen", responses={200: TicketSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)

        ticket = get_ticket(id, for_update=True)
        if ticket.status != Status.RESOLVED:
            raise Conflict("Only resolved tickets can be reopened.")
        _require_own_ticket(request.user, ticket)

        ticket.status = Status.ASSIGNED if ticket.assignee_id else Status.OPEN
        ticket.resolved_at = None
        try:
            # The conversation may have a newer open ticket already (one at a time)
            with transaction.atomic():
                ticket.save(update_fields=["status", "resolved_at", "updated_at"])
        except IntegrityError as exc:
            raise Conflict(
                "This conversation already has another ticket that is not resolved."
            ) from exc
        events.record(
            ticket,
            Event.REOPENED,
            request.user,
            {"reason": safe_text(serializer.validated_data.get("reason") or None)},
        )
        record(request, "ticket.reopened", target=("ticket", ticket.id))
        return _ok(ticket)
