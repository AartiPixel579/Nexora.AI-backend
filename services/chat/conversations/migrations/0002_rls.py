"""Row-Level Security on conversations and messages (B21): only the current tenant's rows
are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("conversations", "0001_initial")]

    operations = [*rls_operations("conversations"), *rls_operations("messages")]
