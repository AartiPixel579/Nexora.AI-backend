"""Row-Level Security on tenants (B09): a tenant can only see its own row."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("tenants", "0001_initial")]

    # The tenants table has no tenant_id column: its own id is the tenant
    operations = [*rls_operations("tenants", column="id")]
