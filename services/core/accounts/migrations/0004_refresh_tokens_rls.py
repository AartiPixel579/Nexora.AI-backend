"""Row-Level Security on refresh_tokens (B10): tokens are tenant-owned like users."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("accounts", "0003_refresh_tokens")]

    operations = [*rls_operations("refresh_tokens")]
