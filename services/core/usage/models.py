"""Usage events and counters (B31; decision 0021).

- UsageEvent: every event another service reports (messages, AI tokens, response times,
  unanswered questions, escalations), for the analytics API.
- UsageCounter: one row per tenant, metric and calendar month (UTC), raised in the same
  transaction as the events, so the quota check reads one row instead of counting events.

Both are tenant-owned tables with Row-Level Security (migrations/0002_rls.py).
"""

import uuid

from django.db import models


class UsageEvent(models.Model):
    class Type(models.TextChoices):
        MESSAGE = "message", "Message answered"
        LLM_TOKENS = "llm_tokens", "AI model tokens"
        RESPONSE_TIME_MS = "response_time_ms", "Response time (ms)"
        UNANSWERED_QUESTION = "unanswered_question", "Unanswered question"
        ESCALATION = "escalation", "Escalation to a human"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="+")
    type = models.CharField(max_length=30, choices=Type.choices)
    value = models.FloatField()
    occurred_at = models.DateTimeField()
    conversation_id = models.UUIDField(null=True, blank=True)
    # Unanswered questions: the (already masked) question, and a key to group equal ones
    question = models.TextField(null=True, blank=True)
    question_key = models.CharField(max_length=500, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    source = models.CharField(max_length=50)  # the service that reported it
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "usage_events"
        indexes = [
            models.Index(fields=["tenant", "type", "occurred_at"], name="usage_tenant_type_time"),
        ]


class UsageCounter(models.Model):
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="+")
    metric = models.CharField(max_length=30)  # messages, llm_tokens
    period_start = models.DateField()  # the 1st of the month (UTC)
    used = models.BigIntegerField(default=0)

    class Meta:
        db_table = "usage_counters"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "metric", "period_start"], name="usage_counter_once"
            ),
            models.CheckConstraint(condition=models.Q(used__gte=0), name="usage_counter_used"),
        ]
