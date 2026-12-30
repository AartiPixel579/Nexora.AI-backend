"""Conversations and their messages (B21, docs/openapi/chat.yaml).

Both tables are tenant-owned: tenant_id + Row-Level Security (migration 0002, decision 0005).
Message texts are stored AFTER the privacy layers (personal data replaced by placeholders),
never as the visitor typed them. Exception: a specialist's reply (role agent, decision 0035)
is stored as written, because the visitor must read it; core keeps a masked copy.
"""

import uuid

from django.db import models


class Conversation(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active"
        HANDED_OFF = "handed_off"
        CLOSED = "closed"

    class Channel(models.TextChoices):
        WIDGET = "widget"  # created with a publishable key
        API = "api"  # created with a secret key

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_id = models.UUIDField()
    api_key_id = models.UUIDField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    channel = models.CharField(max_length=10, choices=Channel.choices)
    language = models.CharField(max_length=10)
    external_ref = models.CharField(max_length=200, null=True, blank=True)
    # The open ticket while handed_off (decision 0035): set by core's handoff events
    ticket_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "conversations"
        indexes = [models.Index(fields=["tenant_id", "-created_at"])]


class Message(models.Model):
    class Role(models.TextChoices):
        USER = "user"
        ASSISTANT = "assistant"
        AGENT = "agent"
        SYSTEM = "system"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_id = models.UUIDField()
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    role = models.CharField(max_length=10, choices=Role.choices)
    content = models.TextField()  # after the privacy layers
    sources = models.JSONField(default=list, blank=True)
    # Pictures shown with an answer (decision 0041): [{"knowledge_source_id", "name"}]
    images = models.JSONField(default=list, blank=True)
    # Agent messages: who wrote it (decision 0035; the name as it was then)
    agent_id = models.UUIDField(null=True, blank=True)
    agent_name = models.CharField(max_length=200, null=True, blank=True)
    # System messages from core's handoff events: the ticket event, so a retry writes nothing
    event_id = models.UUIDField(null=True, blank=True)
    # The assistant could not answer ("I don't know"): reported to core as an unanswered
    # question at the same moment, so the team can write the answer (decision 0037)
    unanswered = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "messages"
        ordering = ["created_at"]
        indexes = [models.Index(fields=["tenant_id", "conversation", "created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["event_id"],
                condition=models.Q(event_id__isnull=False),
                name="messages_event_id_once",
            )
        ]
