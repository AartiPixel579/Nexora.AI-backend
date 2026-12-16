"""Request and response shapes of the template endpoints (forms.yaml, "Templates")."""

from rest_framework import serializers

from form_templates import storage
from form_templates.models import FormTemplate


class UploadRequestSerializer(serializers.Serializer):
    file_name = serializers.CharField(max_length=255)
    content_type = serializers.ChoiceField(choices=list(storage.FILE_TYPES))
    size_bytes = serializers.IntegerField(min_value=1)

    def validate_size_bytes(self, value):
        from django.conf import settings

        if value > settings.FORMS_MAX_UPLOAD_BYTES:
            raise serializers.ValidationError("The file is too large.")
        return value


class UploadUrlSerializer(serializers.Serializer):
    upload_url = serializers.URLField()
    object_key = serializers.CharField()
    expires_in = serializers.IntegerField()


class DownloadUrlSerializer(serializers.Serializer):
    download_url = serializers.URLField()
    expires_in = serializers.IntegerField()


class TemplateFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=FormTemplate.Status.values, required=False)
    page = serializers.IntegerField(required=False)  # checked by the pagination
    page_size = serializers.IntegerField(required=False)


class _TemplateRequest(serializers.Serializer):
    """name / description / document_object_key; `fields` is checked by fields.py."""

    name = serializers.CharField(max_length=200)
    description = serializers.CharField(
        max_length=1000, required=False, allow_null=True, allow_blank=True
    )
    document_object_key = serializers.CharField(max_length=500, required=False, allow_null=True)
    fields = serializers.JSONField()


class CreateTemplateSerializer(_TemplateRequest):
    pass


class UpdateTemplateSerializer(_TemplateRequest):
    name = serializers.CharField(max_length=200, required=False)
    fields = serializers.JSONField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Send at least one attribute to change.")
        return attrs


class FormTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = FormTemplate
        fields = [
            "id", "name", "description", "version", "status", "document_file_name", "fields",
            "created_at", "updated_at",
        ]  # fmt: skip
        read_only_fields = fields
