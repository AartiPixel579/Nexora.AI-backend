"""One log line per request, with the request ID (B03 template).

Example:
  ... INFO nexora.access service=core-service request_id=3f2a... tenant_id=- GET /health/ 200 2ms

Placed right AFTER platform-common's RequestContextMiddleware, so the request ID
is already set when the line is written. Uvicorn's own access log is switched off
(--no-access-log) because it cannot show the request ID.

Health checks run every few seconds, so /health/ is logged at DEBUG level only
(hidden with the normal LOG_LEVEL=INFO).
"""

import logging
import time

from asgiref.sync import iscoroutinefunction, markcoroutinefunction

logger = logging.getLogger("nexora.access")

QUIET_PATHS = {"/health/"}


class AccessLogMiddleware:
    sync_capable = True
    async_capable = True

    def __init__(self, get_response):
        self.get_response = get_response
        if iscoroutinefunction(self.get_response):
            markcoroutinefunction(self)

    def __call__(self, request):
        if iscoroutinefunction(self):
            return self.__acall__(request)
        started = time.perf_counter()
        response = self.get_response(request)
        self._log(request, response, started)
        return response

    async def __acall__(self, request):
        started = time.perf_counter()
        response = await self.get_response(request)
        self._log(request, response, started)
        return response

    @staticmethod
    def _log(request, response, started: float) -> None:
        duration_ms = round((time.perf_counter() - started) * 1000)
        level = logging.DEBUG if request.path in QUIET_PATHS else logging.INFO
        logger.log(
            level,
            "%s %s %s %sms",
            request.method,
            request.path,
            response.status_code,
            duration_ms,
        )
