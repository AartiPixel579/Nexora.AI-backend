"""Adds request_id and tenant_id to every log line (B04 - Kiran).

Add RequestContextLogFilter to a service's log handlers and use LOG_FORMAT
(or any format containing %(request_id)s and %(tenant_id)s).
A complete LOGGING example is in the package README.
"""

from __future__ import annotations

import logging

from platform_common.request_id import get_current_request_id
from platform_common.tenancy.context import get_current_tenant

LOG_FORMAT = (
    "%(asctime)s %(levelname)s %(name)s "
    "request_id=%(request_id)s tenant_id=%(tenant_id)s %(message)s"
)


class RequestContextLogFilter(logging.Filter):
    """Adds record.request_id and record.tenant_id ("-" when not set)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_current_request_id() or "-"
        tenant_id = get_current_tenant()
        record.tenant_id = str(tenant_id) if tenant_id else "-"
        return True  # never drops a log line, only adds information
