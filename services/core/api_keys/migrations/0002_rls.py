"""Row-Level Security on API keys (B11): only the current tenant's keys are visible
(docs/decisions/0005-tenant-isolation-rls.md). api_key_directory has no RLS on purpose:
it is how a key finds its tenant (docs/decisions/0010-api-keys.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("api_keys", "0001_initial")]

    operations = [*rls_operations("api_keys")]
