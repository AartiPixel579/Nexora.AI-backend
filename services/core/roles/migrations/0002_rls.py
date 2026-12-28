"""Row-Level Security on roles (decision 0033): only the current tenant's rows are visible
(docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("roles", "0001_initial")]

    operations = [*rls_operations("roles")]
