"""Request and response shapes of /v1/query-types (decision 0035), as in docs/openapi/core.yaml."""

from rest_framework import serializers

from query_types import services
from query_types.models import QueryType
from tickets.models import Ticket


class SpecialistSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    available = serializers.BooleanField()
    online = serializers.BooleanField()


class QueryTypeSerializer(serializers.ModelSerializer):
    specialists = serializers.SerializerMethodField()
    open_tickets = serializers.SerializerMethodField()

    class Meta:
        model = QueryType
        fields = [
            "id",
            "name",
            "description",
            "example",
            "is_general",
            "specialists",
            "open_tickets",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_specialists(self, query_type) -> list[dict]:
        return SpecialistSerializer(services.specialists(query_type), many=True).data

    def get_open_tickets(self, query_type) -> int:
        return (
            Ticket.objects.filter(query_type=query_type)
            .exclude(status=Ticket.Status.RESOLVED)
            .count()
        )


class InternalQueryTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = QueryType
        fields = ["id", "name", "description", "example", "is_general"]
        read_only_fields = fields


class QueryTypeRequestSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=50, trim_whitespace=True)
    description = serializers.CharField(min_length=1, max_length=300, trim_whitespace=True)
    example = serializers.CharField(
        max_length=300, required=False, allow_blank=True, default="", trim_whitespace=True
    )
    specialist_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=50, required=False, default=list
    )


class UpdateQueryTypeSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=50, trim_whitespace=True, required=False)
    description = serializers.CharField(
        min_length=1, max_length=300, trim_whitespace=True, required=False
    )
    example = serializers.CharField(
        max_length=300, required=False, allow_blank=True, trim_whitespace=True
    )
    specialist_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=50, required=False
    )


class SpecialistChoiceSerializer(serializers.Serializer):
    """A teammate who can be a specialist (decision 0033 update)."""

    id = serializers.UUIDField()
    name = serializers.CharField()
    email = serializers.EmailField()
    role = serializers.CharField()
    role_name = serializers.SerializerMethodField()

    def get_role_name(self, user) -> str:
        if user.role == "custom" and user.custom_role_id:
            return user.custom_role.name
        return ROLE_NAMES.get(user.role, user.role)


class SpecialistChoiceListSerializer(serializers.Serializer):
    items = SpecialistChoiceSerializer(many=True)


# How the ready-made roles are called in the dashboard
ROLE_NAMES = {
    "owner": "Owner",
    "admin": "Admin",
    "knowledge_editor": "Knowledge editor",
    "agent": "Handoff specialist",
    "viewer": "Viewer",
}
