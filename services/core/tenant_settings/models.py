"""Tenant settings and branding, with every version kept (B12).

One row per version. The live (current) settings are the row marked is_live; without a
marked row (tenants from before the marker), the highest version. Nothing is ever deleted:
a change adds a new version that becomes live; "use this version" only moves the marker to
an older version (no new version). Tenant table with Row-Level Security.

`settings` holds the whole snapshot (see services.FIELDS):
display_name, logo_object_key, colors, chatbot_name, welcome_message, tagline,
suggested_questions, languages, default_language, enabled_features, crawl, show_sources.
"""

import uuid

from django.conf import settings as django_settings
from django.db import models


class TenantSettingsVersion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    version = models.PositiveIntegerField()
    settings = models.JSONField()
    change_note = models.TextField(null=True, blank=True)
    restored_from = models.PositiveIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # The version the dashboard, chat and widget use now (at most one per tenant)
    is_live = models.BooleanField(default=False)

    class Meta:
        db_table = "tenant_settings_versions"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "version"], name="tenant_settings_one_row_per_version"
            ),
            models.UniqueConstraint(
                fields=["tenant"],
                condition=models.Q(is_live=True),
                name="tenant_settings_one_live_version",
            ),
        ]

    def __str__(self) -> str:
        return f"settings v{self.version} of {self.tenant_id}"
