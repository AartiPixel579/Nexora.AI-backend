"""Knowledge candidates: agent answers offered as knowledge (B25).

Tenant-owned table with Row-Level Security (migrations/0002_rls.py): queries only
ever see the current tenant's candidates.

Life of a candidate (CandidateStatus in docs/openapi/core.yaml):

    ticket resolved with offer_as_knowledge (and not case_specific)
        --> pending --approve--> approved  (a learned_answer knowledge source is created)
        pending --reject--> rejected       (nothing ever reaches the chatbot's knowledge)

Knowledge editors may list and edit candidates; only owners and admins approve or reject
them (0013 update, from the BRD roles table).

The texts are always saved AFTER the privacy layers (B17): personal data is stored as
placeholders like <PHONE_NUMBER_1>, and such a candidate cannot be approved until a
knowledge editor removes it.
"""

import uuid

from django.conf import settings
from django.db import models


class KnowledgeCandidate(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for review"
        APPROVED = "approved", "Approved (now a knowledge source)"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.PROTECT, related_name="knowledge_candidates"
    )

    class Origin(models.TextChoices):
        # A specialist resolved a handed-over chat and offered the answer (0013)
        HANDOFF = "handoff", "handoff"
        # A teammate wrote an answer to an unanswered question (decision 0037)
        WRITTEN = "written", "written"

    origin = models.CharField(max_length=10, choices=Origin.choices, default=Origin.HANDOFF)
    # Only handoff answers have a ticket and a conversation (decision 0037)
    ticket = models.ForeignKey(
        "tickets.Ticket",
        on_delete=models.PROTECT,
        related_name="knowledge_candidates",
        null=True,
        blank=True,
    )
    # Copied from the ticket (the conversation lives in chat-service)
    conversation_id = models.UUIDField(null=True, blank=True)
    # The end user's question (a draft from the ticket's AI summary, B24) and the agent's
    # answer. Both after the privacy layers. The question may be empty until edited.
    question = models.TextField(blank=True, default="")
    answer = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    # Result of the privacy scan of the question + answer (B17)
    contains_personal_data = models.BooleanField(default=False)
    personal_data_types = models.JSONField(default=list, blank=True)
    review_note = models.TextField(null=True, blank=True)
    # Set when approved; the source may be deleted later (then this becomes null)
    knowledge_source = models.ForeignKey(
        "knowledge.KnowledgeSource",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # The teammate who resolved the ticket and offered the answer (0013 update, for
    # "answered by" on Learned answers). Null for candidates made before this field.
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    # The question grouped like unanswered questions in analytics (same rule: case and extra
    # spaces do not matter), so an unanswered question knows it has an answer (0037)
    question_key = models.CharField(max_length=500, null=True, blank=True)

    def save(self, *args, **kwargs):
        from usage.record import question_key

        self.question_key = question_key(self.question) if self.question.strip() else None
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = {*kwargs["update_fields"], "question_key"}
        super().save(*args, **kwargs)

    class Meta:
        db_table = "knowledge_candidates"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["tenant", "status"], name="candidates_tenant_status"),
            models.Index(fields=["tenant", "created_at"], name="candidates_tenant_created"),
            models.Index(fields=["tenant", "question_key"], name="candidates_tenant_question"),
        ]
        constraints = [
            # A ticket that is reopened and resolved again updates its pending candidate
            # instead of creating a second one
            models.UniqueConstraint(
                fields=["ticket"],
                condition=models.Q(status="pending"),
                name="candidates_one_pending_per_ticket",
            ),
            # A handoff answer has its ticket and conversation; a written one has neither
            models.CheckConstraint(
                condition=(
                    models.Q(origin="handoff", ticket__isnull=False, conversation_id__isnull=False)
                    | models.Q(origin="written", ticket__isnull=True, conversation_id__isnull=True)
                ),
                name="candidates_origin_matches_ticket",
            ),
            # "approved" always points to the source it created (until that is deleted,
            # so this is not a database rule); "pending" never has a reviewer
            models.CheckConstraint(
                condition=~models.Q(status="pending") | models.Q(reviewed_at__isnull=True),
                name="candidates_pending_not_reviewed",
            ),
        ]

    def __str__(self) -> str:
        return f"Knowledge candidate {self.id} ({self.status})"
