"""Row-Level Security on usage events and counters (B31): only the current tenant's rows
are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("usage", "0001_initial")]

    operations = [*rls_operations("usage_events"), *rls_operations("usage_counters")]
