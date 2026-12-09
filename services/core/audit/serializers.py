"""Request and response shapes of the audit log (B29), as in docs/openapi/core.yaml."""

import json

from rest_framework import serializers

from audit.models import AuditEvent
from audit.record import ACTION

# One event's metadata, as JSON, may be at most this long (it is a log, not a store)
MAX_METADATA_BYTES = 4096


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class AuditEventSerializer(serializers.ModelSerializer):
    """AuditEvent. Which service reported it is shown as metadata.source."""

    actor = serializers.SerializerMethodField()
    target = serializers.SerializerMethodField()
    metadata = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = ["id", "action", "actor", "target", "occurred_at", "request_id", "metadata"]
        read_only_fields = fields

    def get_actor(self, event) -> dict:
        return {"type": event.actor_type, "id": event.actor_id}

    def get_target(self, event) -> dict | None:
        if event.target_type is None:
            return None
        return {"type": event.target_type, "id": event.target_id}

    def get_metadata(self, event) -> dict:
        return {**(event.metadata or {}), "source": event.source}


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class AuditFilterSerializer(serializers.Serializer):
    actor_id = serializers.CharField(required=False, max_length=100)
    action = serializers.CharField(required=False, max_length=100)
    # The query parameter is "from", a Python keyword: the view passes it as from_
    from_ = serializers.DateTimeField(required=False)
    to = serializers.DateTimeField(required=False)


class AuditActorSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=AuditEvent.ActorType.values)
    id = serializers.CharField(allow_null=True, max_length=100)


class AuditTargetSerializer(serializers.Serializer):
    type = serializers.CharField(max_length=50)
    id = serializers.CharField(allow_null=True, max_length=100)


class AuditEventInSerializer(serializers.Serializer):
    action = serializers.RegexField(ACTION, max_length=100)
    actor = AuditActorSerializer()
    target = AuditTargetSerializer(required=False, allow_null=True)
    occurred_at = serializers.DateTimeField()
    request_id = serializers.RegexField(
        r"^[A-Za-z0-9._:-]{1,128}$", required=False, allow_null=True
    )
    metadata = serializers.DictField(required=False, default=dict)

    def validate_metadata(self, value):
        if len(json.dumps(value, default=str).encode()) > MAX_METADATA_BYTES:
            raise serializers.ValidationError(
                f"Keep metadata under {MAX_METADATA_BYTES} bytes (IDs and short facts only)."
            )
        return value


class AuditEventsRequestSerializer(serializers.Serializer):
    events = AuditEventInSerializer(many=True, min_length=1, max_length=100)


class EventsAcceptedSerializer(serializers.Serializer):
    accepted = serializers.IntegerField(min_value=0)
