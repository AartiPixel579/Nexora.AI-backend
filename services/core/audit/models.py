"""The audit log: who did what, and when (B29, privacy layer 5).

One row per event: logins, data access, setting changes, approvals, deletions, and
refused attempts. Tenant-owned table with Row-Level Security (migrations/0002_rls.py)
that is APPEND-ONLY (migrations/0003_append_only.py): the database refuses every UPDATE
and DELETE, even from our own code, so nobody can quietly change history.

Shape as in docs/openapi/core.yaml (AuditEvent):
    action      "<resource>.<verb>", e.g. api_key.revoked
    actor       who did it: a user, an API key, a service, or the system
    target      what it was done to (optional), e.g. ("api_key", "<id>")
    metadata    small extra facts: IDs, field names, the IP address - never message
                text, emails or secrets (see audit/record.py)
"""

import uuid

from django.db import models


class AuditEvent(models.Model):
    class ActorType(models.TextChoices):
        USER = "user", "Dashboard user"
        API_KEY = "api_key", "API key"
        SERVICE = "service", "One of our services"
        SYSTEM = "system", "System"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=100)
    actor_type = models.CharField(max_length=10, choices=ActorType.choices)
    actor_id = models.CharField(max_length=100, null=True, blank=True)
    target_type = models.CharField(max_length=50, null=True, blank=True)
    target_id = models.CharField(max_length=100, null=True, blank=True)
    # When it happened (sent by the caller) and when we saved it
    occurred_at = models.DateTimeField()
    recorded_at = models.DateTimeField(auto_now_add=True)
    request_id = models.CharField(max_length=128, null=True, blank=True)
    # Which service reported it: "core", "chat-service", ...
    source = models.CharField(max_length=50)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "audit_events"
        ordering = ["-occurred_at", "-id"]
        indexes = [
            models.Index(fields=["tenant", "occurred_at"], name="audit_tenant_time"),
            models.Index(fields=["tenant", "action", "occurred_at"], name="audit_tenant_action"),
            models.Index(fields=["tenant", "actor_id", "occurred_at"], name="audit_tenant_actor"),
        ]

    def __str__(self) -> str:
        return f"{self.action} by {self.actor_type}:{self.actor_id}"
