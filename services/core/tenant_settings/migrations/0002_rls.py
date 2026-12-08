"""Row-Level Security on settings versions (B12): only the current tenant's settings are
visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("tenant_settings", "0001_initial")]

    operations = [*rls_operations("tenant_settings_versions")]
