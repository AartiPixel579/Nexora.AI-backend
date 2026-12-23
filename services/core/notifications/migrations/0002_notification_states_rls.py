"""Row-Level Security on the bell's read times: only the current tenant's rows are visible
(docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("notifications", "0001_notification_states")]

    operations = [*rls_operations("notification_states")]
