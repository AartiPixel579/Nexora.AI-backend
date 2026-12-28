"""Request and response shapes of knowledge candidates (B25), as in docs/openapi/core.yaml."""

from rest_framework import serializers

from knowledge.serializers import UserRefSerializer
from knowledge_candidates.models import KnowledgeCandidate


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class KnowledgeCandidateSerializer(serializers.ModelSerializer):
    origin = serializers.CharField()
    ticket_id = serializers.UUIDField(allow_null=True)
    knowledge_source_id = serializers.UUIDField(allow_null=True)
    personal_data_types = serializers.ListField(child=serializers.CharField())
    reviewed_by = UserRefSerializer(allow_null=True)
    # The ticket's query type, for the badge on Learned answers (decision 0035)
    query_type = serializers.SerializerMethodField()
    answered_by = UserRefSerializer(allow_null=True)

    class Meta:
        model = KnowledgeCandidate
        fields = [
            "id",
            "origin",
            "ticket_id",
            "conversation_id",
            "question",
            "answer",
            "status",
            "contains_personal_data",
            "personal_data_types",
            "review_note",
            "knowledge_source_id",
            "created_at",
            "answered_by",
            "reviewed_by",
            "reviewed_at",
            "query_type",
        ]
        read_only_fields = fields

    def get_query_type(self, candidate) -> dict | None:
        query_type = candidate.ticket.query_type if candidate.ticket_id else None
        return {"id": str(query_type.id), "name": query_type.name} if query_type else None


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class CandidateFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=KnowledgeCandidate.Status.choices, required=False)


class WriteAnswerSerializer(serializers.Serializer):
    """WriteAnswerRequest (decision 0037): an answer to an unanswered question."""

    question = serializers.CharField(min_length=1, max_length=1000, trim_whitespace=True)
    answer = serializers.CharField(min_length=1, max_length=5000, trim_whitespace=True)


class UpdateCandidateSerializer(serializers.Serializer):
    """UpdateCandidateRequest: at least one of question / answer."""

    question = serializers.CharField(min_length=1, required=False, trim_whitespace=True)
    answer = serializers.CharField(min_length=1, required=False, trim_whitespace=True)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Send a new question or answer.")
        return attrs


class ReviewNoteSerializer(serializers.Serializer):
    """ReviewNoteRequest: an optional note for approve / reject."""

    note = serializers.CharField(required=False, allow_null=True, allow_blank=True)
