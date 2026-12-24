"""Knowledge sources: the websites and documents a client's chatbot answers from (B13).

Tenant-owned table with Row-Level Security (migrations/0002_rls.py): queries only
ever see the current tenant's sources.

Life of a source (KnowledgeSourceStatus in docs/openapi/core.yaml):

    pending --approve--> approved --worker--> ingesting --> partially_ready --> ready
                                              ingesting --> ready | failed
    pending --reject---> rejected
    any (except deleting) --delete--> deleting --worker--> deleted --30 days--> row removed
    deleted (within 30 days) --restore--> approved (was live) | pending, as a new version

Deleting (decision 0034): the worker removes the chunks but keeps the original (uploaded
file, website address), so the source can be restored - read again - for
KNOWLEDGE_RESTORE_DAYS. After that a daily job removes the file and then the row.
    partially_ready | ready | failed | rejected --new-version--> pending (version + 1)

Nothing is ever ingested before an owner or admin approves it: the worker can
only move a source on from "approved" (see ALLOWED_WORKER_STATUS below).

Fast-first ingestion (decision 0015): partially_ready = some pages are searchable while the
rest is still being read. The worker's updates can arrive late or twice, so backwards updates
are ignored (IGNORED_WORKER_STATUS) and the page counters only grow.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models.functions import Coalesce


class KnowledgeSource(models.Model):
    class Type(models.TextChoices):
        URL = "url", "Website"
        FILE = "file", "Document"
        LEARNED_ANSWER = "learned_answer", "Learned answer"  # created by the system later

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved, job queued"
        INGESTING = "ingesting", "Being read"
        PARTIALLY_READY = "partially_ready", "Partly searchable, still being read"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"
        REJECTED = "rejected", "Rejected"
        DELETING = "deleting", "Being deleted"
        DELETED = "deleted", "Deleted"  # kept in the list with who asked, why and who approved

    # Types a user can add (learned answers are created by the system, later)
    USER_TYPES = (Type.URL, Type.FILE)
    # What the worker may report (contract: SourceStatusUpdate.status)
    WORKER_STATUSES = (Status.INGESTING, Status.PARTIALLY_READY, Status.READY, Status.FAILED)
    # A new version may only be started from these
    NEW_VERSION_FROM = frozenset(
        {Status.PARTIALLY_READY, Status.READY, Status.FAILED, Status.REJECTED}
    )
    # What the worker may report, and from which status (contract: SourceStatusUpdate).
    # The same status again is allowed: Celery may run a job twice, and partially_ready
    # comes once per batch of pages.
    ALLOWED_WORKER_STATUS = {
        Status.INGESTING: frozenset({Status.APPROVED, Status.INGESTING}),
        Status.PARTIALLY_READY: frozenset(
            {Status.APPROVED, Status.INGESTING, Status.PARTIALLY_READY}
        ),
        Status.READY: frozenset(
            {Status.APPROVED, Status.INGESTING, Status.PARTIALLY_READY, Status.READY}
        ),
        Status.FAILED: frozenset({Status.APPROVED, Status.INGESTING}),
    }
    # Late updates that would move a source backwards: answered 200, nothing changes
    # (decision 0015). Any other combination is a 409.
    IGNORED_WORKER_STATUS = {
        Status.INGESTING: frozenset({Status.PARTIALLY_READY, Status.READY}),
        Status.PARTIALLY_READY: frozenset({Status.READY}),
        Status.READY: frozenset(),
        Status.FAILED: frozenset({Status.PARTIALLY_READY, Status.READY}),
    }
    # Counters that only grow within one version (decision 0015)
    COUNTERS = ("pages_total", "pages_ready", "pages_failed", "chunk_count")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.PROTECT, related_name="knowledge_sources"
    )
    type = models.CharField(max_length=20, choices=Type.choices)
    name = models.CharField(max_length=200)

    # Websites
    url = models.URLField(max_length=2000, null=True, blank=True)
    # Documents: the file of the newest version, in file storage
    file_name = models.CharField(max_length=255, null=True, blank=True)
    content_type = models.CharField(max_length=100, null=True, blank=True)
    size_bytes = models.BigIntegerField(null=True, blank=True)
    object_key = models.CharField(max_length=500, null=True, blank=True)
    # Learned answers: {"question": ..., "answer": ...}
    content = models.JSONField(null=True, blank=True)

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    status_detail = models.TextField(null=True, blank=True)
    # The newest version (being reviewed or ingested) ...
    version = models.PositiveIntegerField(default=1)
    # ... and the one the chatbot answers from right now (null until the first has a
    # searchable page; a new version takes over only when it is ready)
    active_version = models.PositiveIntegerField(null=True, blank=True)
    # Counters of the newest version (start again at null with a new version). Pages: null for
    # DOCX files and learned answers; for websites, the crawled pages (decision 0015)
    chunk_count = models.PositiveIntegerField(null=True, blank=True)
    pages_total = models.PositiveIntegerField(null=True, blank=True)
    pages_ready = models.PositiveIntegerField(null=True, blank=True)
    pages_failed = models.PositiveIntegerField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_reason = models.TextField(null=True, blank=True)
    last_ingested_at = models.DateTimeField(null=True, blank=True)

    # Deleting and restoring (decision 0034). removed_after is when the daily job removes the
    # source for good; restorable is set once the worker has removed the chunks (sources
    # deleted before 0034 lost their files then and stay not restorable).
    deleted_at = models.DateTimeField(null=True, blank=True)
    removed_after = models.DateTimeField(null=True, blank=True)
    restorable = models.BooleanField(default=False)
    # What a restore brings back: this version (the live one when deleted, else the newest)
    restore_version = models.PositiveIntegerField(null=True, blank=True)
    was_live = models.BooleanField(default=False)

    class Meta:
        db_table = "knowledge_sources"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["tenant", "status"], name="knowledge_tenant_status"),
            models.Index(fields=["tenant", "created_at"], name="knowledge_tenant_created"),
        ]
        constraints = [
            # A website always has a URL; a document always has its file
            models.CheckConstraint(
                condition=~models.Q(type="url") | models.Q(url__isnull=False),
                name="knowledge_url_has_url",
            ),
            models.CheckConstraint(
                condition=~models.Q(type="file") | models.Q(object_key__isnull=False),
                name="knowledge_file_has_object",
            ),
            # Searchable + unreadable pages never exceed the total (decision 0015)
            models.CheckConstraint(
                condition=models.Q(pages_total__isnull=True)
                | models.Q(
                    pages_total__gte=Coalesce(models.F("pages_ready"), 0)
                    + Coalesce(models.F("pages_failed"), 0)
                ),
                name="knowledge_pages_within_total",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.type}, v{self.version}, {self.status})"


class KnowledgeSourceVersion(models.Model):
    """One version of a source, kept for good: what it was and who did what, when.

    The acknowledgement in the dashboard ("Added ... by Aarti (Knowledge editor) - Approved ...
    by Aarti Goyal (Owner)") and the version history come from here. Names and roles are
    copied at the moment of the action, so they stay true when someone is renamed, gets
    another role or leaves. A null role means it was not recorded (versions from before this
    table existed) or there was no person (an API key, the system).
    """

    class Review(models.TextChoices):
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    source = models.ForeignKey(KnowledgeSource, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()

    # What this version was
    url = models.URLField(max_length=2000, null=True, blank=True)
    file_name = models.CharField(max_length=255, null=True, blank=True)
    content_type = models.CharField(max_length=100, null=True, blank=True)
    size_bytes = models.BigIntegerField(null=True, blank=True)
    object_key = models.CharField(max_length=500, null=True, blank=True)
    content = models.JSONField(null=True, blank=True)
    restored_from = models.PositiveIntegerField(null=True, blank=True)

    # Who added it, as they were at that moment
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    added_by_name = models.CharField(max_length=200, null=True, blank=True)
    added_by_role = models.CharField(max_length=20, null=True, blank=True)
    added_at = models.DateTimeField()

    # Who approved or rejected it, as they were at that moment
    review = models.CharField(max_length=10, choices=Review.choices, null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reviewed_by_name = models.CharField(max_length=200, null=True, blank=True)
    reviewed_by_role = models.CharField(max_length=20, null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejected_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = "knowledge_source_versions"
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["source", "version"], name="knowledge_version_unique")
        ]
        indexes = [
            models.Index(fields=["tenant", "source", "-version"], name="knowledge_version_list")
        ]

    def __str__(self) -> str:
        return f"{self.source_id} v{self.version}"


class KnowledgeSourceRequest(models.Model):
    """A change that an owner or admin must approve first, with the reason for it:
    make an older version live again, or delete the source (decision 0027).

    Names and roles are copied at that moment, like the version records. At most one request
    per source waits at a time.
    """

    class Kind(models.TextChoices):
        RESTORE = "restore", "Make an older version live"
        DELETE = "delete", "Delete the source"
        UNDELETE = "undelete", "Restore a deleted source"  # decision 0034

    class State(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    source = models.ForeignKey(KnowledgeSource, on_delete=models.CASCADE, related_name="requests")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    version = models.PositiveIntegerField(null=True, blank=True)  # restore only
    reason = models.TextField()
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    requested_by_name = models.CharField(max_length=200, null=True, blank=True)
    requested_by_role = models.CharField(max_length=20, null=True, blank=True)
    requested_at = models.DateTimeField()

    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_by_name = models.CharField(max_length=200, null=True, blank=True)
    decided_by_role = models.CharField(max_length=20, null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(null=True, blank=True)  # why rejected (or a note)

    class Meta:
        db_table = "knowledge_source_requests"
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["source"],
                condition=models.Q(state="pending"),
                name="knowledge_one_waiting_request",
            )
        ]
        indexes = [
            models.Index(
                fields=["tenant", "source", "-requested_at"], name="knowledge_request_list"
            )
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.source_id} ({self.state})"
