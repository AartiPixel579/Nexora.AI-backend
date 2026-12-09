"""Row-Level Security on the audit log (B29): only the current tenant's events are
visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]

    operations = [*rls_operations("audit_events")]
