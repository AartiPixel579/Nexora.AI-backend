"""Row-Level Security on knowledge sources (B13): only the current tenant's sources
are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0001_initial")]

    operations = [*rls_operations("knowledge_sources")]
