"""Shared code for all Nexora.AI services (B04).

Modules:
- platform_common.tenancy.context        the current tenant for this request
- platform_common.tenancy.service_token  short-lived service-to-service tokens
- platform_common.request_id             the current request ID
- platform_common.middleware             Django middleware that ties it together
- platform_common.headers                header names + headers for internal calls
- platform_common.log_context            adds request_id / tenant_id to log lines

Ownership: tenancy/db.py (SET LOCAL app.tenant_id) is Aarti's (B09);
privacy/ is Aarti's (B17).
"""

__version__ = "0.1.0"
