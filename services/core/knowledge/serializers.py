"""Request and response shapes for knowledge sources (B13), as in docs/openapi/core.yaml."""

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from knowledge import storage
from knowledge.models import KnowledgeSource
from tenant_settings import services as tenant_settings

Type = KnowledgeSource.Type
Status = KnowledgeSource.Status


class WebUrlField(serializers.URLField):
    """A website address: only http:// and https:// (no ftp://, file://, ...)."""

    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 2000)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not value.lower().startswith(("http://", "https://")):
            raise serializers.ValidationError("Only http:// and https:// addresses are allowed.")
        return value


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class UserRefSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()


class ActorSerializer(serializers.Serializer):
    """Who did something, as they were at that moment: id null for an API key or the system,
    role null when there was no person or it was not recorded."""

    id = serializers.UUIDField(allow_null=True)
    name = serializers.CharField(allow_null=True)
    role = serializers.CharField(allow_null=True)


def actor(user_id, name, role) -> dict | None:
    if user_id is None and name is None:
        return None
    return {"id": user_id, "name": name, "role": role}


class SourceRequestSerializer(serializers.Serializer):
    """A change waiting for (or decided by) an owner or admin, with its reason (0027)."""

    id = serializers.UUIDField()
    kind = serializers.ChoiceField(choices=["restore", "delete", "undelete"])
    version = serializers.IntegerField(allow_null=True)
    reason = serializers.CharField()
    state = serializers.ChoiceField(choices=["pending", "approved", "rejected"])
    requested_by = ActorSerializer(allow_null=True)
    requested_at = serializers.DateTimeField()
    decided_by = ActorSerializer(allow_null=True)
    decided_at = serializers.DateTimeField(allow_null=True)
    decision_note = serializers.CharField(allow_null=True)


def restorable_now(source) -> bool:
    """A deleted source can still be restored (decision 0034)."""
    return (
        source.status == KnowledgeSource.Status.DELETED
        and source.restorable
        and source.removed_after is not None
        and timezone.now() < source.removed_after
    )


def request_body(item) -> dict:
    return {
        "id": item.id,
        "kind": item.kind,
        "version": item.version,
        "reason": item.reason,
        "state": item.state,
        "requested_by": actor(item.requested_by_id, item.requested_by_name, item.requested_by_role),
        "requested_at": item.requested_at,
        "decided_by": (
            actor(item.decided_by_id, item.decided_by_name, item.decided_by_role)
            if item.decided_at
            else None
        ),
        "decided_at": item.decided_at,
        "decision_note": item.decision_note,
    }


class CreateRequestSerializer(serializers.Serializer):
    # undelete = restore a deleted source (decision 0034)
    kind = serializers.ChoiceField(choices=["restore", "delete", "undelete"])
    version = serializers.IntegerField(min_value=1, required=False)
    reason = serializers.CharField(min_length=1, max_length=1000)

    def validate(self, data):
        if data["kind"] == "restore" and "version" not in data:
            raise serializers.ValidationError({"version": ["Which version should go live?"]})
        return data


class KnowledgeSourceSerializer(serializers.ModelSerializer):
    created_by = UserRefSerializer(allow_null=True)
    approved_by = UserRefSerializer(allow_null=True)
    # The acknowledgement of the newest version (from its version record; null when the source
    # has no record yet - then the dashboard shows created_by / approved_by)
    version_added_by = serializers.SerializerMethodField()
    version_added_at = serializers.SerializerMethodField()
    version_review = serializers.SerializerMethodField()
    version_reviewed_by = serializers.SerializerMethodField()
    version_reviewed_at = serializers.SerializerMethodField()
    last_request = serializers.SerializerMethodField()
    # Deleted sources (decision 0034)
    can_restore = serializers.SerializerMethodField()

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_can_restore(self, source) -> bool:
        return restorable_now(source)

    @extend_schema_field(SourceRequestSerializer(allow_null=True))
    def get_last_request(self, source):
        found = (self.context.get("requests") or {}).get(source.id)
        return SourceRequestSerializer(request_body(found)).data if found else None

    def _record(self, source):
        records = self.context.get("records")
        return records.get(source.id) if records is not None else None

    @extend_schema_field(ActorSerializer(allow_null=True))
    def get_version_added_by(self, source):
        record = self._record(source)
        if record is None:
            return None
        return actor(record.added_by_id, record.added_by_name, record.added_by_role)

    @extend_schema_field(OpenApiTypes.DATETIME)
    def get_version_added_at(self, source):
        record = self._record(source)
        return serializers.DateTimeField().to_representation(record.added_at) if record else None

    @extend_schema_field(serializers.ChoiceField(choices=["approved", "rejected"], allow_null=True))
    def get_version_review(self, source):
        record = self._record(source)
        return record.review if record else None

    @extend_schema_field(ActorSerializer(allow_null=True))
    def get_version_reviewed_by(self, source):
        record = self._record(source)
        if record is None or record.review is None:
            return None
        return actor(record.reviewed_by_id, record.reviewed_by_name, record.reviewed_by_role)

    @extend_schema_field(OpenApiTypes.DATETIME)
    def get_version_reviewed_at(self, source):
        record = self._record(source)
        if record is None or record.reviewed_at is None:
            return None
        return serializers.DateTimeField().to_representation(record.reviewed_at)

    class Meta:
        model = KnowledgeSource
        fields = [
            "id",
            "type",
            "name",
            "url",
            "file_name",
            "content_type",
            "size_bytes",
            "status",
            "status_detail",
            "version",
            "active_version",
            "chunk_count",
            "pages_total",
            "pages_ready",
            "pages_failed",
            "created_by",
            "created_at",
            "approved_by",
            "approved_at",
            "rejected_reason",
            "last_ingested_at",
            "version_added_by",
            "version_added_at",
            "version_review",
            "version_reviewed_by",
            "version_reviewed_at",
            "last_request",
            "deleted_at",
            "removed_after",
            "can_restore",
        ]
        read_only_fields = fields


INTERNAL_FIELDS = ["object_key", "download_url", "content", "crawl"]


class InternalKnowledgeSourceSerializer(KnowledgeSourceSerializer):
    """What the ingestion worker needs: + object_key, download_url, content, crawl."""

    download_url = serializers.SerializerMethodField()
    content = serializers.SerializerMethodField()
    crawl = serializers.SerializerMethodField()

    class Meta(KnowledgeSourceSerializer.Meta):
        fields = [*KnowledgeSourceSerializer.Meta.fields, *INTERNAL_FIELDS]
        read_only_fields = fields

    def get_download_url(self, source) -> str | None:
        if source.type != Type.FILE or not source.object_key:
            return None
        return storage.create_download_url(source.object_key)

    def get_content(self, source) -> dict | None:
        if source.type != Type.LEARNED_ANSWER:
            return None
        return source.content

    def get_crawl(self, source) -> dict | None:
        """The company's crawl limits (B12) and its plan's pages per website file (0025)."""
        if source.type != Type.URL:
            return None
        return tenant_settings.crawl_for_worker(source.tenant)


class UploadUrlSerializer(serializers.Serializer):
    upload_url = serializers.URLField()
    object_key = serializers.CharField()
    expires_in = serializers.IntegerField()


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class SourceFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Status.choices, required=False)
    type = serializers.ChoiceField(choices=Type.choices, required=False)
    # Words in the name, website address or file name (decision 0038)
    search = serializers.CharField(max_length=200, required=False, allow_blank=True)


class UploadRequestSerializer(serializers.Serializer):
    file_name = serializers.CharField(min_length=1, max_length=255)
    content_type = serializers.ChoiceField(choices=list(storage.FILE_TYPES))
    size_bytes = serializers.IntegerField(min_value=1)

    def validate(self, attrs):
        limit = storage.max_upload_bytes(attrs["content_type"])
        if attrs["size_bytes"] > limit:
            raise serializers.ValidationError(
                {"size_bytes": [f"The file is too large (at most {limit // (1024 * 1024)} MB)."]}
            )
        return attrs


class CreateSourceSerializer(serializers.Serializer):
    """CreateUrlSourceRequest or CreateFileSourceRequest, chosen by `type`."""

    type = serializers.ChoiceField(choices=KnowledgeSource.USER_TYPES)
    name = serializers.CharField(min_length=1, max_length=200)
    url = WebUrlField(required=False)
    object_key = serializers.CharField(required=False, max_length=500)

    def validate(self, attrs):
        needed, not_allowed = ("url", "object_key")
        if attrs["type"] == Type.FILE:
            needed, not_allowed = not_allowed, needed
        errors = {}
        if not attrs.get(needed):
            errors[needed] = ["This field is required."]
        if not_allowed in attrs:
            errors[not_allowed] = [f"Not allowed for type {attrs['type']}."]
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class UpdateSourceSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=200, required=False)
    url = WebUrlField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Send at least one of: name, url.")
        return attrs


class NewVersionSerializer(serializers.Serializer):
    object_key = serializers.CharField(required=False, max_length=500)


class RejectSerializer(serializers.Serializer):
    reason = serializers.CharField(min_length=1, max_length=1000)


class StatusUpdateSerializer(serializers.Serializer):
    """SourceStatusUpdate: the ingestion worker reports progress."""

    version = serializers.IntegerField(min_value=1)
    status = serializers.ChoiceField(choices=KnowledgeSource.WORKER_STATUSES)
    status_detail = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=1000
    )
    chunk_count = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    # Fast-first ingestion (decision 0015): only for sources with pages (PDF, websites)
    pages_total = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    pages_ready = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    pages_failed = serializers.IntegerField(required=False, allow_null=True, min_value=0)

    def validate(self, attrs):
        status = attrs["status"]
        errors = {}
        if status == Status.READY and attrs.get("chunk_count") is None:
            errors["chunk_count"] = ["Required with status ready."]
        if status == Status.PARTIALLY_READY:
            # Sent only once a page is searchable
            if attrs.get("pages_total") is None:
                errors["pages_total"] = ["Required with status partially_ready."]
            if not attrs.get("pages_ready"):
                errors["pages_ready"] = ["At least 1 with status partially_ready."]
        if errors:
            raise serializers.ValidationError(errors)
        check_pages_within_total(
            attrs.get("pages_total"), attrs.get("pages_ready"), attrs.get("pages_failed")
        )
        return attrs


def check_pages_within_total(total, ready, failed) -> None:
    """Searchable + unreadable pages may not exceed the total (400 validation_error)."""
    if total is not None and (ready or 0) + (failed or 0) > total:
        raise serializers.ValidationError(
            {"pages_total": ["pages_ready + pages_failed may not be greater than pages_total."]}
        )


class SourcePreviewSerializer(serializers.Serializer):
    """GET /v1/knowledge-sources/{id}/preview: what "Preview" shows, by source type."""

    type = serializers.ChoiceField(choices=["file", "url", "learned_answer"])
    file_url = serializers.URLField(allow_null=True)
    file_name = serializers.CharField(allow_null=True)
    content_type = serializers.CharField(allow_null=True)
    size_bytes = serializers.IntegerField(allow_null=True)
    expires_at = serializers.DateTimeField(allow_null=True)
    website_url = serializers.URLField(allow_null=True)
    question = serializers.CharField(allow_null=True)
    answer = serializers.CharField(allow_null=True)


class SourceVersionSerializer(serializers.Serializer):
    """GET /v1/knowledge-sources/{id}/versions: one version with its acknowledgement."""

    version = serializers.IntegerField()
    is_newest = serializers.BooleanField()
    is_active = serializers.BooleanField()
    restored_from = serializers.IntegerField(allow_null=True)
    url = serializers.URLField(allow_null=True)
    file_name = serializers.CharField(allow_null=True)
    content_type = serializers.CharField(allow_null=True)
    size_bytes = serializers.IntegerField(allow_null=True)
    added_by = ActorSerializer(allow_null=True)
    added_at = serializers.DateTimeField()
    review = serializers.ChoiceField(choices=["approved", "rejected"], allow_null=True)
    reviewed_by = ActorSerializer(allow_null=True)
    reviewed_at = serializers.DateTimeField(allow_null=True)
    rejected_reason = serializers.CharField(allow_null=True)


def version_body(record, source, highest: int) -> dict:
    return {
        "version": record.version,
        "is_newest": record.version == highest,
        "is_active": record.version == source.active_version,
        "restored_from": record.restored_from,
        "url": record.url,
        "file_name": record.file_name,
        "content_type": record.content_type,
        "size_bytes": record.size_bytes,
        "added_by": actor(record.added_by_id, record.added_by_name, record.added_by_role),
        "added_at": record.added_at,
        "review": record.review,
        "reviewed_by": (
            actor(record.reviewed_by_id, record.reviewed_by_name, record.reviewed_by_role)
            if record.review
            else None
        ),
        "reviewed_at": record.reviewed_at,
        "rejected_reason": record.rejected_reason,
    }


# ---------------------------------------------------------------------
# Pictures for chat-service (decision 0041)
# ---------------------------------------------------------------------
class InternalImageSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()


class InternalImageUrlSerializer(serializers.Serializer):
    url = serializers.URLField()
    name = serializers.CharField()
    content_type = serializers.CharField()
    expires_at = serializers.DateTimeField()
