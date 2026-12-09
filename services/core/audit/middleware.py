"""Saves refused attempts after the response (B29).

A request that ends with an error rolls its transaction back (ATOMIC_REQUESTS), and every
row it wrote is gone. So refused attempts are saved HERE, after the response, outside the
request's transaction, in their own one, as their tenant (Row-Level Security):

1. events kept on the request with audit.record.record_after() (e.g. auth.login_failed);
2. access.denied for every 403 given to a logged-in caller (wrong role, someone else's
   ticket, an owner-only action ...). 404s are not logged: another tenant's data is
   "not found" on purpose, and every unknown ID would only add noise.

Placed right after platform-common's RequestContextMiddleware (the request ID is still
set). If saving fails, the user still gets their response: it is logged, never raised.
"""

from __future__ import annotations

import logging

from asgiref.sync import iscoroutinefunction, markcoroutinefunction, sync_to_async

from audit.record import PENDING, record_after, tenant_of
from platform_common.tenancy.db import tenant_transaction

logger = logging.getLogger("nexora.audit")


def _note_access_denied(request, response) -> None:
    user = getattr(request, "user", None)  # DRF copies its user onto Django's request
    if response.status_code != 403 or not getattr(user, "is_authenticated", False):
        return
    if tenant_of(request) is None:
        return
    data = getattr(response, "data", None)
    reason = data.get("error", {}).get("message", "") if isinstance(data, dict) else ""
    record_after(
        request,
        "access.denied",
        metadata={"method": request.method, "path": request.path, "reason": reason},
    )


def after_response(request, response) -> None:
    try:
        _note_access_denied(request, response)
    except Exception:  # noqa: BLE001 - the audit must never break the response
        logger.exception("could not note access.denied")
    for event in getattr(request, PENDING, None) or []:
        try:
            with tenant_transaction(event.tenant_id):
                event.save(force_insert=True)
        except Exception:  # noqa: BLE001
            logger.exception("could not save audit event %s", event.action)
    setattr(request, PENDING, [])


class AuditMiddleware:
    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        if iscoroutinefunction(self.get_response):
            markcoroutinefunction(self)

    def __call__(self, request):
        if iscoroutinefunction(self):
            return self.__acall__(request)
        response = self.get_response(request)
        after_response(request, response)
        return response

    async def __acall__(self, request):
        response = await self.get_response(request)
        if response.status_code == 403 or getattr(request, PENDING, None):
            await sync_to_async(after_response)(request, response)
        return response
