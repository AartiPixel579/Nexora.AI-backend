"""Requests and answers of /v1/roles and /v1/permissions (decision 0033)."""

from rest_framework import serializers

from roles import catalogue


class PermissionSerializer(serializers.Serializer):
    key = serializers.CharField()
    group = serializers.CharField()
    label = serializers.CharField()
    needs = serializers.ListField(child=serializers.CharField())


class RoleSerializer(serializers.Serializer):
    # "owner", "admin", "knowledge_editor", "agent", or the id of a role the owner created
    key = serializers.CharField()
    id = serializers.UUIDField(allow_null=True)
    name = serializers.CharField()
    kind = serializers.ChoiceField(choices=["owner", "builtin", "custom"])
    permissions = serializers.ListField(child=serializers.CharField())
    # Still the defaults (ready-made roles the owner did not change)
    is_default = serializers.BooleanField()
    people = serializers.IntegerField()


class _PermissionsField(serializers.ListField):
    child = serializers.CharField()

    def to_internal_value(self, data):
        keys = set(super().to_internal_value(data))
        unknown = sorted(keys - catalogue.ALL)
        if unknown:
            raise serializers.ValidationError(f"Unknown permissions: {', '.join(unknown)}.")
        return keys


class CreateRoleSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=50, trim_whitespace=True)
    permissions = _PermissionsField()


class UpdateRoleSerializer(serializers.Serializer):
    name = serializers.CharField(min_length=1, max_length=50, trim_whitespace=True, required=False)
    permissions = _PermissionsField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Send a new name or permissions.")
        return attrs
