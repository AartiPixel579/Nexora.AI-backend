"""Row-Level Security on query types and their specialists (decision 0035): only the current
tenant's rows are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("query_types", "0001_initial")]

    operations = [*rls_operations("query_types"), *rls_operations("query_type_specialists")]
