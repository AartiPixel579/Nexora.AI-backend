"""Row-Level Security on the version records of knowledge sources: only the current tenant's
records are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0005_source_versions")]

    operations = [*rls_operations("knowledge_source_versions")]
