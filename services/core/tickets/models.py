"""Tickets: conversations a human agent must handle (B22, human handoff).

Tenant-owned tables with Row-Level Security (migrations/0002_rls.py): queries only
ever see the current tenant's tickets and their history.

Life of a ticket (TicketStatus in docs/openapi/core.yaml):

    open (nobody assigned) --assign--> assigned --resolve--> resolved
    assigned --unassign--> open
    resolved --reopen--> assigned (or open if nobody is assigned)

chat-service opens tickets (escalation, B23); a conversation has at most ONE ticket
that is not resolved (a database rule, so two escalation rules firing at the same
moment still make one ticket). Every action is recorded as a TicketEvent.
"""

import uuid

from django.conf import settings
from django.db import models


class Ticket(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open (nobody assigned)"
        ASSIGNED = "assigned", "Assigned to an agent"
        RESOLVED = "resolved", "Resolved"

    class Priority(models.TextChoices):
        LOW = "low", "Low"
        NORMAL = "normal", "Normal"
        HIGH = "high", "High"

    class Reason(models.TextChoices):
        # Why chat-service escalated (B23 escalation rules)
        NO_GOOD_ANSWER = "no_good_answer", "No good answer found"
        USER_REQUESTED = "user_requested", "The user asked for a person"
        SENSITIVE_TOPIC = "sensitive_topic", "Sensitive topic"
        REPEATED_FAILURES = "repeated_failures", "Repeated failures"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="tickets")
    # The conversation lives in chat-service (another database schema): only its ID here
    conversation_id = models.UUIDField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    reason = models.CharField(max_length=30, choices=Reason.choices)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tickets",
    )
    # Written by the AI (B24); never sent to the user automatically
    # Decision 0035: the query type the AI sorted it into (null for tickets from before),
    # and the visitor's question as handed over (masked by chat-service, then by core)
    query_type = models.ForeignKey(
        "query_types.QueryType",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tickets",
    )
    question = models.TextField(null=True, blank=True)
    summary = models.TextField(null=True, blank=True)
    suggested_reply = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "tickets"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["tenant", "status"], name="tickets_tenant_status"),
            models.Index(fields=["tenant", "assignee"], name="tickets_tenant_assignee"),
            models.Index(fields=["tenant", "created_at"], name="tickets_tenant_created"),
        ]
        constraints = [
            # At most one ticket per conversation that is not resolved yet
            models.UniqueConstraint(
                fields=["tenant", "conversation_id"],
                condition=~models.Q(status="resolved"),
                name="tickets_one_unresolved_per_conversation",
            ),
            # "assigned" always has an agent; "open" never has one
            models.CheckConstraint(
                condition=~models.Q(status="assigned") | models.Q(assignee__isnull=False),
                name="tickets_assigned_has_assignee",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="open") | models.Q(assignee__isnull=True),
                name="tickets_open_has_no_assignee",
            ),
        ]

    def __str__(self) -> str:
        return f"Ticket {self.id} ({self.status})"


class TicketEvent(models.Model):
    """One entry in a ticket's history: what happened, who did it, and when."""

    class Type(models.TextChoices):
        CREATED = "created", "Created"
        ASSIGNED = "assigned", "Assigned"
        UNASSIGNED = "unassigned", "Unassigned"
        SUGGESTION_ADDED = "suggestion_added", "AI suggestion added"
        REPLY_SENT = "reply_sent", "Reply sent"
        RESOLVED = "resolved", "Resolved"
        REOPENED = "reopened", "Reopened"
        QUERY_TYPE_CHANGED = "query_type_changed", "Query type changed"

    class ActorType(models.TextChoices):
        USER = "user", "Dashboard user"
        SERVICE = "service", "One of our services"
        SYSTEM = "system", "System"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="events")
    type = models.CharField(max_length=30, choices=Type.choices)
    actor_type = models.CharField(max_length=10, choices=ActorType.choices)
    # Copied at the time of the event, so the history stays readable if a user leaves
    actor_id = models.CharField(max_length=100, null=True, blank=True)
    actor_name = models.CharField(max_length=200, null=True, blank=True)
    # Depends on the type (contract: TicketEvent.data). Texts are privacy-protected (B17).
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ticket_events"
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["ticket", "created_at"], name="ticket_events_ticket_time")]

    def __str__(self) -> str:
        return f"{self.type} on ticket {self.ticket_id}"
