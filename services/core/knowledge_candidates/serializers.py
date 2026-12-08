"""Request and response shapes of knowledge candidates (B25), as in docs/openapi/core.yaml."""

from rest_framework import serializers

from knowledge.serializers import UserRefSerializer
from knowledge_candidates.models import KnowledgeCandidate


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class KnowledgeCandidateSerializer(serializers.ModelSerializer):
    ticket_id = serializers.UUIDField()
    knowledge_source_id = serializers.UUIDField(allow_null=True)
    personal_data_types = serializers.ListField(child=serializers.CharField())
    reviewed_by = UserRefSerializer(allow_null=True)

    class Meta:
        model = KnowledgeCandidate
        fields = [
            "id",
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
            "reviewed_by",
            "reviewed_at",
        ]
        read_only_fields = fields


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class CandidateFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=KnowledgeCandidate.Status.choices, required=False)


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
