"""Django app that switches the tenant guard on (B09).

Add "platform_common.tenancy" to INSTALLED_APPS: from then on every new
database connection runs every query with the current tenant set in Postgres.
"""

from django.apps import AppConfig
from django.db.backends.signals import connection_created


class TenancyConfig(AppConfig):
    name = "platform_common.tenancy"
    label = "platform_common_tenancy"
    verbose_name = "Tenant isolation (Row-Level Security)"

    def ready(self):
        from platform_common.tenancy.db import install_tenant_guard

        connection_created.connect(
            install_tenant_guard, dispatch_uid="platform_common_tenant_guard"
        )
