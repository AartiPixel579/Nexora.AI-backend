"""Conversations and their messages (B21, docs/openapi/chat.yaml).

Both tables are tenant-owned: tenant_id + Row-Level Security (migration 0002, decision 0005).
Message texts are stored AFTER the privacy layers (personal data replaced by placeholders),
never as the visitor typed them.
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
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "messages"
        ordering = ["created_at"]
        indexes = [models.Index(fields=["tenant_id", "conversation", "created_at"])]
