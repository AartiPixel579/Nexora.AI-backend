import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0004_active_versions_view"),
        ("tenants", "0002_rls"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="KnowledgeSourceVersion",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("version", models.PositiveIntegerField()),
                ("url", models.URLField(blank=True, max_length=2000, null=True)),
                ("file_name", models.CharField(blank=True, max_length=255, null=True)),
                ("content_type", models.CharField(blank=True, max_length=100, null=True)),
                ("size_bytes", models.BigIntegerField(blank=True, null=True)),
                ("object_key", models.CharField(blank=True, max_length=500, null=True)),
                ("content", models.JSONField(blank=True, null=True)),
                ("restored_from", models.PositiveIntegerField(blank=True, null=True)),
                ("added_by_name", models.CharField(blank=True, max_length=200, null=True)),
                ("added_by_role", models.CharField(blank=True, max_length=20, null=True)),
                ("added_at", models.DateTimeField()),
                (
                    "review",
                    models.CharField(
                        blank=True,
                        choices=[("approved", "Approved"), ("rejected", "Rejected")],
                        max_length=10,
                        null=True,
                    ),
                ),
                ("reviewed_by_name", models.CharField(blank=True, max_length=200, null=True)),
                ("reviewed_by_role", models.CharField(blank=True, max_length=20, null=True)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("rejected_reason", models.TextField(blank=True, null=True)),
                (
                    "added_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "reviewed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="versions",
                        to="knowledge.knowledgesource",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="tenants.tenant",
                    ),
                ),
            ],
            options={
                "db_table": "knowledge_source_versions",
                "ordering": ["-version"],
                "indexes": [
                    models.Index(
                        fields=["tenant", "source", "-version"], name="knowledge_version_list"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("source", "version"), name="knowledge_version_unique"
                    )
                ],
            },
        ),
    ]
