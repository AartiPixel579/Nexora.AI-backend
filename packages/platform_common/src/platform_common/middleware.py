"""Request context middleware (B04 - Kiran).

Add it near the TOP of every service's MIDDLEWARE:
    "platform_common.middleware.RequestContextMiddleware",

For every request it:
1. takes the caller's X-Request-ID if it is safe, otherwise creates a new one,
   stores it (get_current_request_id(), request.request_id) and clears any old tenant;
2. runs the view (authentication may set the tenant there);
3. adds X-Request-ID to the response and ALWAYS clears the request ID and tenant,
   even if the view raised an error - threads are reused, so nothing may leak
   into the next request.

Works with sync and async views (our services run under Uvicorn / ASGI).

Note for streaming responses (e.g. Server-Sent Events, B21): the response body is
produced AFTER this middleware has finished, so the context is already cleared.
Capture get_current_tenant() in the view and wrap the generator in tenant_context().
"""

from __future__ import annotations

from asgiref.sync import iscoroutinefunction, markcoroutinefunction

from platform_common.headers import REQUEST_ID_HEADER
from platform_common.request_id import (
    request_id_from_header,
    reset_current_request_id,
    set_current_request_id,
)
from platform_common.tenancy.context import reset_current_tenant


class RequestContextMiddleware:
    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        if iscoroutinefunction(self.get_response):
            markcoroutinefunction(self)

    def __call__(self, request):
        if iscoroutinefunction(self):
            return self.__acall__(request)
        request_id = self._start(request)
        try:
            response = self.get_response(request)
        finally:
            self._finish()
        response[REQUEST_ID_HEADER] = request_id
        return response

    async def __acall__(self, request):
        request_id = self._start(request)
        try:
            response = await self.get_response(request)
        finally:
            self._finish()
        response[REQUEST_ID_HEADER] = request_id
        return response

    @staticmethod
    def _start(request) -> str:
        request_id = request_id_from_header(request.headers.get(REQUEST_ID_HEADER))
        request.request_id = request_id
        reset_current_tenant()  # never start with a tenant left over from another request
        set_current_request_id(request_id)
        return request_id

    @staticmethod
    def _finish() -> None:
        reset_current_request_id()
        reset_current_tenant()
