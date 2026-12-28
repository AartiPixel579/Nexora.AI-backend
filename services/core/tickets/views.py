"""Ticket endpoints for dashboard users (B22), as in docs/openapi/core.yaml.

Read (owner, admin, agent, viewer):  GET /v1/tickets, GET /v1/tickets/{id},
                                     GET /v1/tickets/{id}/events
Act  (owner, admin, agent):          POST /v1/tickets/{id}/assign
                                     POST /v1/tickets/{id}/replies
                                     POST /v1/tickets/{id}/resolve
                                     POST /v1/tickets/{id}/reopen

Extra rules for agents ("Handoff specialists"; owners and admins may do everything):
- they only see tickets of the query types they answer, or assigned to them (decision
  0035); any other ticket is "not found";
- assign: an agent may only assign the ticket to themselves (or unassign their own);
- replies, resolve, reopen: only on tickets assigned to them;
- query-type ("Reassign type", 0035): only for tickets of a type they answer.

The visitor hears what happens (who joined, busy, left): handoff_events tells chat-service
after the commit.

Every view runs in one database transaction (ATOMIC_REQUESTS) as the user's tenant
(Row-Level Security), so another tenant's ticket is simply "not found". Actions lock
the ticket row, so two agents acting at the same moment are handled one after the other.
"""

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from query_types import services as query_types
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response
from roles import services as access

from accounts.models import User
from accounts.permissions import HasPermission
from audit.record import record
from knowledge_candidates import services as knowledge_candidates
from platform_common.errors import Conflict
from platform_common.pagination import PagePagination
from tickets import delivery, events, handoff_events, routing
from tickets.models import Ticket, TicketEvent
from tickets.privacy import safe_text
from tickets.serializers import (
    AssignSerializer,
    ChangeQueryTypeSerializer,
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


def visible(user) -> object:
    """The tickets this user may see: all, or for an agent their types', their own, and
    those from before decision 0035 (no type: every agent saw them then)."""
    tickets = Ticket.objects.select_related("assignee", "query_type")
    if isinstance(user, User) and not access.has(user, "handoff.all"):
        tickets = tickets.filter(
            Q(query_type_id__in=query_types.types_of(user))
            | Q(assignee=user)
            | Q(query_type__isnull=True)
        )
    return tickets


def get_ticket(ticket_id, *, for_update: bool = False, user=None) -> Ticket:
    tickets = visible(user)
    if for_update:
        tickets = tickets.select_for_update(of=("self",))
    ticket = tickets.filter(id=ticket_id).first()
    if ticket is None:
        raise NotFound("Ticket not found.")
    return ticket


def _is_admin(user: User) -> bool:
    """May act on anyone's tickets and assign them (decision 0033: handoff.manage)."""
    return access.has(user, "handoff.manage")


def _require_own_ticket(user: User, ticket: Ticket) -> None:
    """Agents may only work on tickets assigned to them."""
    if not _is_admin(user) and ticket.assignee_id != user.id:
        raise PermissionDenied("Agents can only act on tickets assigned to them.")


def _ok(ticket: Ticket) -> Response:
    return Response(TicketSerializer(ticket).data)


class TicketListView(GenericAPIView):
    permission_classes = [HasPermission.of("handoff.view")]
    serializer_class = TicketSerializer
    pagination_class = PagePagination

    @extend_schema(
        operation_id="tickets_list",
        parameters=[
            OpenApiParameter("status", str, enum=Status.values),
            OpenApiParameter("assignee_id", str),
            OpenApiParameter("priority", str, enum=Ticket.Priority.values),
            OpenApiParameter("query_type_id", str),
            OpenApiParameter("mine", bool),
        ],
        responses={200: TicketSerializer(many=True)},
    )
    def get(self, request):
        filters = TicketFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        # No tenant filter needed: Row-Level Security only returns this tenant's tickets
        tickets = visible(request.user).order_by("-created_at", "-id")
        for field in ("status", "priority", "assignee_id", "query_type_id"):
            if field in filters.validated_data:
                tickets = tickets.filter(**{field: filters.validated_data[field]})
        if filters.validated_data["mine"]:  # the Handoff inbox: my types, or mine
            user = request.user
            tickets = tickets.filter(
                Q(query_type_id__in=query_types.types_of(user)) | Q(assignee=user)
            )
        page = self.paginate_queryset(tickets)
        return self.get_paginated_response(TicketSerializer(page, many=True).data)


class TicketDetailView(GenericAPIView):
    permission_classes = [HasPermission.of("handoff.view")]
    serializer_class = TicketSerializer

    @extend_schema(operation_id="tickets_get")
    def get(self, request, id):
        ticket = get_ticket(id, user=request.user)
        # Data access (B29): a ticket holds an end user's conversation
        record(request, "ticket.viewed", target=("ticket", ticket.id), metadata={"part": "details"})
        return _ok(ticket)


class TicketEventsView(GenericAPIView):
    permission_classes = [HasPermission.of("handoff.view")]
    serializer_class = TicketEventSerializer
    pagination_class = PagePagination

    @extend_schema(operation_id="tickets_events", responses={200: TicketEventSerializer(many=True)})
    def get(self, request, id):
        ticket = get_ticket(id, user=request.user)
        record(request, "ticket.viewed", target=("ticket", ticket.id), metadata={"part": "history"})
        page = self.paginate_queryset(ticket.events.order_by("created_at", "id"))
        return self.get_paginated_response(TicketEventSerializer(page, many=True).data)


class AssignView(GenericAPIView):
    permission_classes = [HasPermission.of("handoff.reply")]
    serializer_class = AssignSerializer

    @extend_schema(operation_id="tickets_assign", responses={200: TicketSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        assignee_id = serializer.validated_data["assignee_id"]
        user = request.user

        ticket = get_ticket(id, for_update=True, user=user)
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
            event = events.record(ticket, Event.UNASSIGNED, user)
            handoff_events.notify(ticket, event, handoff_events.WAITING)
            record(request, "ticket.unassigned", target=("ticket", ticket.id))
            return _ok(ticket)

        # Row-Level Security: only users of this tenant can be found
        assignee = User.objects.filter(
            access.who_has("handoff.reply"), id=assignee_id, is_active=True
        ).first()
        if assignee is None:
            raise DRFValidationError(
                {"assignee_id": ["No active owner, admin or agent of this company has this ID."]}
            )
        ticket.assignee = assignee
        ticket.status = Status.ASSIGNED
        ticket.save(update_fields=["assignee", "status", "updated_at"])
        event = events.record(
            ticket, Event.ASSIGNED, user, {"assignee_id": str(assignee.id), "automatic": False}
        )
        handoff_events.notify(ticket, event, handoff_events.ASSIGNED, agent=assignee)
        record(
            request,
            "ticket.assigned",
            target=("ticket", ticket.id),
            metadata={"assignee_id": str(assignee.id)},
        )
        return _ok(ticket)


class ReplyView(GenericAPIView):
    permission_classes = [HasPermission.of("handoff.reply")]
    serializer_class = ReplySerializer

    @extend_schema(operation_id="tickets_reply", responses={201: TicketEventSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ticket = get_ticket(id, for_update=True, user=request.user)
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
    permission_classes = [HasPermission.of("handoff.reply")]
    serializer_class = ResolveSerializer

    @extend_schema(operation_id="tickets_resolve", responses={200: TicketSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ticket = get_ticket(id, for_update=True, user=request.user)
        if ticket.status == Status.RESOLVED:
            raise Conflict("This ticket is already resolved.")
        _require_own_ticket(request.user, ticket)

        ticket.status = Status.RESOLVED
        ticket.resolved_at = timezone.now()
        ticket.save(update_fields=["status", "resolved_at", "updated_at"])
        # B25 reads offer_as_knowledge / case_specific from this event to create a
        # knowledge candidate (an answer that only fits this case is never offered)
        resolved = events.record(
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
            knowledge_candidates.offer_from_ticket(ticket, answered_by=request.user)
        # The visitor: "<name> has left the chat. You can keep asking me." (decision 0035)
        handoff_events.notify(
            ticket, resolved, handoff_events.RESOLVED, agent=ticket.assignee or request.user
        )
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
    permission_classes = [HasPermission.of("handoff.reply")]
    serializer_class = ReopenSerializer

    @extend_schema(operation_id="tickets_reopen", responses={200: TicketSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)

        ticket = get_ticket(id, for_update=True, user=request.user)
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
        reopened = events.record(
            ticket,
            Event.REOPENED,
            request.user,
            {"reason": safe_text(serializer.validated_data.get("reason") or None)},
        )
        handoff_events.notify(ticket, reopened, handoff_events.REOPENED, agent=ticket.assignee)
        record(request, "ticket.reopened", target=("ticket", ticket.id))
        return _ok(ticket)


class ChangeQueryTypeView(GenericAPIView):
    """ "Reassign type" (decision 0035): move the ticket to another query type; it is
    unassigned and routed again to that type's available specialists."""

    permission_classes = [HasPermission.of("handoff.reply")]
    serializer_class = ChangeQueryTypeSerializer

    @extend_schema(operation_id="tickets_change_query_type", responses={200: TicketSerializer})
    def post(self, request, id):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user

        ticket = get_ticket(id, for_update=True, user=user)
        if ticket.status == Status.RESOLVED:
            raise Conflict(RESOLVED_CONFLICT)
        if (
            not _is_admin(user)
            and ticket.query_type_id is not None  # from before 0035: every agent saw these
            and ticket.query_type_id not in query_types.types_of(user)
        ):
            raise PermissionDenied(
                "Only specialists of this ticket's query type can move it to another type."
            )
        target = query_types.find(serializer.validated_data["query_type_id"])
        if target is None:
            raise DRFValidationError(
                {"query_type_id": ["No query type of this company has this ID."]}
            )
        if target.id == ticket.query_type_id:
            return _ok(ticket)
        before = ticket.query_type_id
        routing.move(ticket, target, by=user)
        record(
            request,
            "ticket.query_type_changed",
            target=("ticket", ticket.id),
            metadata={
                "from_query_type_id": str(before) if before else None,
                "to_query_type_id": str(target.id),
                "assignee_id": str(ticket.assignee_id) if ticket.assignee_id else None,
            },
        )
        return _ok(ticket)
