"""Fast-first ingestion (decision 0015): status partially_ready and the page counters."""

import django.db.models.expressions
import django.db.models.functions.comparison
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("knowledge", "0002_rls"),
        ("tenants", "0002_rls"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="knowledgesource",
            name="pages_failed",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="knowledgesource",
            name="pages_ready",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="knowledgesource",
            name="pages_total",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="knowledgesource",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Waiting for approval"),
                    ("approved", "Approved, job queued"),
                    ("ingesting", "Being read"),
                    ("partially_ready", "Partly searchable, still being read"),
                    ("ready", "Ready"),
                    ("failed", "Failed"),
                    ("rejected", "Rejected"),
                    ("deleting", "Being deleted"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="knowledgesource",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("pages_total__isnull", True),
                    (
                        "pages_total__gte",
                        django.db.models.expressions.CombinedExpression(
                            django.db.models.functions.comparison.Coalesce(
                                models.F("pages_ready"), 0
                            ),
                            "+",
                            django.db.models.functions.comparison.Coalesce(
                                models.F("pages_failed"), 0
                            ),
                        ),
                    ),
                    _connector="OR",
                ),
                name="knowledge_pages_within_total",
            ),
        ),
    ]
