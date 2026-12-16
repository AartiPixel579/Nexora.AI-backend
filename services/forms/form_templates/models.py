"""Form templates (B26; docs/openapi/forms.yaml, "Templates").

FormTemplate         the template as the dashboard sees it: its CURRENT version.
FormTemplateVersion  every version, unchanged forever: a submission keeps the version it
                     began with (B26 part 2), also after the template changed.

Both are tenant tables with Row-Level Security (decision 0005): queries only ever see the
current tenant's rows, so another tenant's template is simply "not found".
"""

import uuid

from django.db import models


class FormTemplate(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        ARCHIVED = "archived", "Archived (no new submissions)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_id = models.UUIDField()
    name = models.CharField(max_length=200)
    description = models.TextField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    # The current version's field list and document (copied from FormTemplateVersion)
    fields = models.JSONField()
    document_object_key = models.CharField(max_length=500, null=True, blank=True)
    document_file_name = models.CharField(max_length=255, null=True, blank=True)
    created_by = models.UUIDField(null=True, blank=True)  # the dashboard user (core's id)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "form_templates"
        indexes = [models.Index(fields=["tenant_id", "status", "-created_at"])]


class FormTemplateVersion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant_id = models.UUIDField()
    template = models.ForeignKey(FormTemplate, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    name = models.CharField(max_length=200)
    fields = models.JSONField()
    document_object_key = models.CharField(max_length=500, null=True, blank=True)
    document_file_name = models.CharField(max_length=255, null=True, blank=True)
    created_by = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "form_template_versions"
        constraints = [
            models.UniqueConstraint(fields=["template", "version"], name="one_row_per_version")
        ]
