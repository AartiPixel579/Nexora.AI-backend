"""Row-Level Security on users (B09): only the current tenant's users are visible.

user_directory deliberately has NO RLS: login needs it before the tenant is
known (docs/decisions/0005-tenant-isolation-rls.md).
"""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("accounts", "0001_initial")]

    operations = [*rls_operations("users")]
