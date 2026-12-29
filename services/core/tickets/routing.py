"""Routing a handed-over ticket to an available specialist (decision 0035).

At once, to the ticket's query type's answerer who is online (dashboard open: it checked in
within 2 minutes) with the fewest unresolved tickets; ties: the one whose last assignment is
the oldest. Nobody online: the ticket stays open in the type's queue, where every answerer of
the type sees it and can take it.

Since 2026-12-29 (decision 0035 update) the Available/Away switch is gone from the dashboard:
having the dashboard open is what counts. The `available` field and its endpoint stay for
older clients but no longer decide routing.
"""

from __future__ import annotations

from datetime import datetime

from django.db.models import Count, Q
from query_types import services as query_types

from accounts.models import User
from tickets import events, handoff_events
from tickets.models import Ticket, TicketEvent

EPOCH = datetime.min


def _ready(user: User) -> bool:
    return user.online


def pick(query_type) -> User | None:
    ready = [user for user in query_types.answerers(query_type) if _ready(user)]
    if not ready:
        return None
    ids = [user.id for user in ready]
    load = dict(
        User.objects.filter(id__in=ids)
        .annotate(
            open_tickets=Count(
                "assigned_tickets", filter=~Q(assigned_tickets__status=Ticket.Status.RESOLVED)
            )
        )
        .values_list("id", "open_tickets")
    )
    last: dict[str, datetime] = {}
    assigned = TicketEvent.objects.filter(type=TicketEvent.Type.ASSIGNED).order_by("-created_at")
    for event in assigned.only("data", "created_at")[:500]:
        user_id = (event.data or {}).get("assignee_id")
        if user_id and user_id not in last:
            last[user_id] = event.created_at.replace(tzinfo=None)

    def order(user: User):
        return (load.get(user.id, 0), last.get(str(user.id), EPOCH), user.name, str(user.id))

    return min(ready, key=order)


def route(ticket: Ticket) -> TicketEvent | None:
    """Assign the (open, unassigned) ticket to an available answerer of its type.

    Returns the `assigned` event, or None when nobody is available (the ticket waits).
    """
    if ticket.query_type is None:
        ticket.query_type = query_types.general()
        ticket.save(update_fields=["query_type", "updated_at"])
    person = pick(ticket.query_type)
    if person is None:
        return None
    ticket.assignee = person
    ticket.status = Ticket.Status.ASSIGNED
    ticket.save(update_fields=["assignee", "status", "updated_at"])
    return events.record(
        ticket,
        TicketEvent.Type.ASSIGNED,
        None,  # the system routed it
        {"assignee_id": str(person.id), "automatic": True},
    )


def move(ticket: Ticket, to, *, by) -> Ticket:
    """Move an unresolved ticket to another query type and route it again ("Reassign type",
    or its type was deleted). The visitor hears who joined, or that the team is busy."""
    before = ticket.query_type_id
    ticket.query_type = to
    ticket.assignee = None
    ticket.status = Ticket.Status.OPEN
    ticket.save(update_fields=["query_type", "assignee", "status", "updated_at"])
    changed = events.record(
        ticket,
        TicketEvent.Type.QUERY_TYPE_CHANGED,
        by,
        {
            "from_query_type_id": str(before) if before else None,
            "to_query_type_id": str(to.id),
        },
    )
    assigned = route(ticket)
    if assigned is not None:
        handoff_events.notify(ticket, assigned, handoff_events.ASSIGNED, agent=ticket.assignee)
    else:
        handoff_events.notify(ticket, changed, handoff_events.WAITING)
    return ticket
