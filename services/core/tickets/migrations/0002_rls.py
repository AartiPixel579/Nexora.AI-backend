"""Row-Level Security on tickets and their history (B22): only the current tenant's rows
are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("tickets", "0001_initial")]

    operations = [*rls_operations("tickets"), *rls_operations("ticket_events")]
