"""Request and response shapes of the tickets API (B22), as in docs/openapi/core.yaml."""

from rest_framework import serializers

from knowledge.serializers import UserRefSerializer
from tickets.models import Ticket, TicketEvent


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class QueryTypeRefSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()


class TicketSerializer(serializers.ModelSerializer):
    assignee = UserRefSerializer(allow_null=True)
    query_type = QueryTypeRefSerializer(allow_null=True)

    class Meta:
        model = Ticket
        fields = [
            "id",
            "conversation_id",
            "status",
            "reason",
            "priority",
            "assignee",
            "query_type",
            "question",
            "summary",
            "suggested_reply",
            "created_at",
            "updated_at",
            "resolved_at",
        ]


class EventActorSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=TicketEvent.ActorType.choices)
    id = serializers.CharField(allow_null=True)
    name = serializers.CharField(allow_null=True)


class TicketEventSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()
    data = serializers.JSONField()

    class Meta:
        model = TicketEvent
        fields = ["id", "created_at", "type", "actor", "data"]

    def get_actor(self, event: TicketEvent) -> dict:
        return {"type": event.actor_type, "id": event.actor_id, "name": event.actor_name}


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class TicketFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Ticket.Status.choices, required=False)
    priority = serializers.ChoiceField(choices=Ticket.Priority.choices, required=False)
    assignee_id = serializers.UUIDField(required=False)
    query_type_id = serializers.UUIDField(required=False)
    mine = serializers.BooleanField(required=False, default=False)


class ChangeQueryTypeSerializer(serializers.Serializer):
    query_type_id = serializers.UUIDField()


class AssignSerializer(serializers.Serializer):
    # Required, but may be null (null = unassign)
    assignee_id = serializers.UUIDField(allow_null=True)


class ReplySerializer(serializers.Serializer):
    message = serializers.CharField(min_length=1, max_length=4000, trim_whitespace=True)
    used_suggestion = serializers.BooleanField()


class ResolveSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=4000)
    offer_as_knowledge = serializers.BooleanField(required=False, default=False)
    case_specific = serializers.BooleanField(required=False, default=False)


class ReopenSerializer(serializers.Serializer):
    reason = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=4000
    )


class InternalCreateSerializer(serializers.Serializer):
    conversation_id = serializers.UUIDField()
    reason = serializers.ChoiceField(choices=Ticket.Reason.choices)
    priority = serializers.ChoiceField(
        choices=Ticket.Priority.choices, required=False, default=Ticket.Priority.NORMAL
    )
    # Decision 0035: the type the AI chose (null/unknown -> "General"), the visitor's question
    query_type_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    question = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=4000, default=None
    )


class SuggestionSerializer(serializers.Serializer):
    summary = serializers.CharField(min_length=1, trim_whitespace=True)
    # Decision 0035: chat-service sends only Mira's summary (no answer to suggest when the
    # knowledge had none); an older caller may still send a suggested reply
    suggested_reply = serializers.CharField(
        min_length=1, trim_whitespace=True, required=False, allow_null=True, default=None
    )
