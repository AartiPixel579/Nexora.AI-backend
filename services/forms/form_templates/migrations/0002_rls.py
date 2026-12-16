"""Row-Level Security on form templates and their versions (B26): only the current
tenant's rows are visible (docs/decisions/0005-tenant-isolation-rls.md)."""

from django.db import migrations

from platform_common.tenancy.db import rls_operations


class Migration(migrations.Migration):
    dependencies = [("form_templates", "0001_initial")]

    operations = [*rls_operations("form_templates"), *rls_operations("form_template_versions")]
