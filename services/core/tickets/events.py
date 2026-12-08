"""Recording a ticket's history (B22): one TicketEvent per action."""

from __future__ import annotations

from accounts.models import User
from platform_common.tenancy.service_token import ServiceIdentity
from tickets.models import Ticket, TicketEvent

Actor = TicketEvent.ActorType


def record(ticket: Ticket, event_type: str, by, data: dict | None = None) -> TicketEvent:
    """Add an event to the ticket's history.

    by: the dashboard User, the calling service (ServiceIdentity), or None = the system.
    """
    if isinstance(by, User):
        actor_type, actor_id, actor_name = Actor.USER, str(by.id), by.name
    elif isinstance(by, ServiceIdentity):
        actor_type, actor_id, actor_name = Actor.SERVICE, None, by.service
    else:
        actor_type, actor_id, actor_name = Actor.SYSTEM, None, None
    return TicketEvent.objects.create(
        tenant_id=ticket.tenant_id,
        ticket=ticket,
        type=event_type,
        actor_type=actor_type,
        actor_id=actor_id,
        actor_name=actor_name,
        data=data or {},
    )
