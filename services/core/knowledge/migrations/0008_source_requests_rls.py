"""Row-Level Security on the approval requests of knowledge sources: only the current
tenant's requests are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("knowledge", "0007_source_requests")]

    operations = [*rls_operations("knowledge_source_requests")]
