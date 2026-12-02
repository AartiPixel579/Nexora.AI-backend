"""Header names and headers for internal (service-to-service) calls (B04 - Kiran).

Use internal_headers() whenever one of our services calls another one, e.g.
    headers = internal_headers("core-service")
and send them with whatever HTTP client the service uses.
"""

from __future__ import annotations

import uuid

from platform_common.request_id import get_current_request_id
from platform_common.tenancy.context import get_current_tenant
from platform_common.tenancy.service_token import SERVICE_TOKEN_HEADER, create_service_token

REQUEST_ID_HEADER = "X-Request-ID"

__all__ = ["REQUEST_ID_HEADER", "SERVICE_TOKEN_HEADER", "internal_headers"]


def internal_headers(
    target_service: str, *, tenant_id: uuid.UUID | str | None = None
) -> dict[str, str]:
    """Headers for calling another of our services.

    - X-Service-Token: a fresh 60-second token for `target_service`, carrying the tenant
      (the given tenant_id, or else the current request's tenant, if any)
    - X-Request-ID: the current request ID, so the same ID appears in the other
      service's logs
    """
    tenant = tenant_id if tenant_id is not None else get_current_tenant()
    headers = {SERVICE_TOKEN_HEADER: create_service_token(target_service, tenant_id=tenant)}
    request_id = get_current_request_id()
    if request_id:
        headers[REQUEST_ID_HEADER] = request_id
    return headers
