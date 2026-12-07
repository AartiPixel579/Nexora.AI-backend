"""Request and response shapes for API keys (B11), as in docs/openapi/core.yaml."""

from rest_framework import serializers

from api_keys.keys import clean_domains
from api_keys.models import ApiKey
from knowledge.serializers import UserRefSerializer


class DomainListField(serializers.ListField):
    child = serializers.CharField(max_length=253)

    def to_internal_value(self, data):
        domains = super().to_internal_value(data)
        try:
            return clean_domains(domains)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc


class ApiKeySerializer(serializers.ModelSerializer):
    """ApiKey: never the full key, only prefix + last 4 characters."""

    prefix = serializers.CharField(read_only=True)
    created_by = UserRefSerializer(allow_null=True)
    replaced_by = serializers.UUIDField(source="replaced_by_id", allow_null=True)

    class Meta:
        model = ApiKey
        fields = [
            "id",
            "type",
            "name",
            "prefix",
            "last4",
            "allowed_domains",
            "created_at",
            "created_by",
            "last_used_at",
            "revoked_at",
            "replaced_by",
        ]
        read_only_fields = fields


class ApiKeyWithSecretSerializer(serializers.Serializer):
    api_key = ApiKeySerializer()
    key = serializers.CharField(help_text="The full key. Shown only once.")


class ApiKeyFilterSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=ApiKey.Type.choices, required=False)
    include_revoked = serializers.BooleanField(required=False, default=False)


class CreateApiKeySerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=ApiKey.Type.choices)
    name = serializers.CharField(min_length=1, max_length=100)
    allowed_domains = DomainListField(required=False)

    def validate(self, attrs):
        if attrs["type"] == ApiKey.Type.SECRET and attrs.get("allowed_domains"):
            raise serializers.ValidationError(
                {"allowed_domains": ["Only publishable keys have allowed domains."]}
            )
        return attrs


class UpdateApiKeySerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=100, required=False)
    allowed_domains = DomainListField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Send at least one of: name, allowed_domains.")
        return attrs
