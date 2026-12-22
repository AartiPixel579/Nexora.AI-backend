"""Request and response shapes for tenant settings (B12), as in docs/openapi/core.yaml."""

import re

from rest_framework import serializers

from knowledge.serializers import UserRefSerializer
from tenant_settings import logo

# Language codes like en, hi, en-IN (ISO 639 + optional region)
_LANGUAGE = re.compile(r"^(?P<language>[a-zA-Z]{2,3})(?:-(?P<region>[a-zA-Z]{2}))?$")
MAX_LANGUAGES = 20


class ColorsSerializer(serializers.Serializer):
    primary = serializers.RegexField(r"^#[0-9A-Fa-f]{6}$")
    secondary = serializers.RegexField(r"^#[0-9A-Fa-f]{6}$")
    background = serializers.RegexField(r"^#[0-9A-Fa-f]{6}$")
    text = serializers.RegexField(r"^#[0-9A-Fa-f]{6}$")


class EnabledFeaturesSerializer(serializers.Serializer):
    voice = serializers.BooleanField()
    forms = serializers.BooleanField()
    human_handoff = serializers.BooleanField()
    learning = serializers.BooleanField()


class CrawlSettingsSerializer(serializers.Serializer):
    """Website reading limits (decision 0025): changed by the owner only (views.py)."""

    max_pages = serializers.IntegerField(min_value=1, max_value=1000)
    max_depth = serializers.IntegerField(min_value=2, max_value=10)


class LanguageField(serializers.CharField):
    """'EN-in' -> 'en-IN'."""

    def to_internal_value(self, data):
        value = super().to_internal_value(data).strip()
        match = _LANGUAGE.match(value)
        if match is None:
            raise serializers.ValidationError(f"'{value}' is not a language code like en or hi-IN.")
        language = match["language"].lower()
        return f"{language}-{match['region'].upper()}" if match["region"] else language


class LanguageListField(serializers.ListField):
    child = LanguageField()

    def to_internal_value(self, data):
        languages = list(dict.fromkeys(super().to_internal_value(data)))  # no duplicates
        if not languages:
            raise serializers.ValidationError("At least one language is needed.")
        if len(languages) > MAX_LANGUAGES:
            raise serializers.ValidationError(f"At most {MAX_LANGUAGES} languages.")
        return languages


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class WidgetConfigSerializer(serializers.Serializer):
    """The public part, for the website widget."""

    display_name = serializers.CharField()
    logo_url = serializers.URLField(allow_null=True)
    colors = ColorsSerializer()
    chatbot_name = serializers.CharField()
    welcome_message = serializers.CharField(allow_blank=True)
    tagline = serializers.CharField(allow_null=True)
    languages = serializers.ListField(child=serializers.CharField())
    default_language = serializers.CharField()
    enabled_features = EnabledFeaturesSerializer()


class PublicWidgetConfigSerializer(WidgetConfigSerializer):
    """/v1/widget/config: the branding plus the key's websites. The chat page uses them to tell
    the browser that only these websites may show the bubble (frame-ancestors)."""

    allowed_domains = serializers.ListField(child=serializers.CharField())


class TenantSettingsSerializer(WidgetConfigSerializer):
    version = serializers.IntegerField()
    crawl = CrawlSettingsSerializer()
    updated_at = serializers.DateTimeField()
    updated_by = UserRefSerializer(allow_null=True)


class SettingsVersionSummarySerializer(serializers.Serializer):
    version = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    created_by = UserRefSerializer(allow_null=True)
    change_note = serializers.CharField(allow_null=True)
    restored_from = serializers.IntegerField(allow_null=True)


class SettingsVersionSerializer(SettingsVersionSummarySerializer):
    settings = serializers.SerializerMethodField()

    def get_settings(self, row) -> dict:
        return TenantSettingsSerializer(settings_body(row)).data


def settings_body(row) -> dict:
    """A settings version as the API shows it (logo_url instead of the storage key)."""
    snapshot = row.settings
    return {
        "version": row.version,
        **{name: snapshot[name] for name in snapshot if name != "logo_object_key"},
        "logo_url": logo.logo_url(snapshot.get("logo_object_key")),
        "updated_at": row.created_at,
        "updated_by": row.created_by,
    }


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class UpdateTenantSettingsSerializer(serializers.Serializer):
    expected_version = serializers.IntegerField(min_value=1)
    change_note = serializers.CharField(required=False, allow_null=True, max_length=500)
    display_name = serializers.CharField(required=False, min_length=1, max_length=200)
    logo_object_key = serializers.CharField(required=False, allow_null=True, max_length=500)
    colors = ColorsSerializer(required=False)
    chatbot_name = serializers.CharField(required=False, min_length=1, max_length=100)
    welcome_message = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    tagline = serializers.CharField(required=False, allow_null=True, max_length=200)
    languages = LanguageListField(required=False)
    default_language = LanguageField(required=False)
    enabled_features = EnabledFeaturesSerializer(required=False)
    crawl = CrawlSettingsSerializer(required=False)

    NOT_SETTINGS = ("expected_version", "change_note")

    def validate(self, attrs):
        if not any(name not in self.NOT_SETTINGS for name in attrs):
            raise serializers.ValidationError("Send at least one setting to change.")
        return attrs


class LogoUploadRequestSerializer(serializers.Serializer):
    content_type = serializers.ChoiceField(choices=list(logo.EXTENSIONS))
    size_bytes = serializers.IntegerField(min_value=1, max_value=logo.MAX_BYTES)


class RollbackRequestSerializer(serializers.Serializer):
    change_note = serializers.CharField(required=False, allow_null=True, max_length=500)
