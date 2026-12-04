"""One error format for every Nexora.AI API (B06 - Kiran).

Every error response looks like this (docs/openapi/README.md, section "Errors"):

    {"error": {"code": "...", "message": "...", "details": {...}, "request_id": "..."}}

Use in a service's settings:
    REST_FRAMEWORK = {"EXCEPTION_HANDLER": "platform_common.errors.exception_handler", ...}
and in its config/urls.py (for URLs that are not DRF views, e.g. an unknown URL):
    handler404 = "platform_common.errors.page_not_found"
    handler500 = "platform_common.errors.server_error"

In views, raise DRF's normal exceptions (ValidationError, NotFound, ...) or the
classes below. Never put internal details (SQL, stack traces) into a message:
unexpected errors become "internal_error" and are only written to the log.
"""

from __future__ import annotations

import logging
import math

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404, JsonResponse
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import set_rollback

from platform_common.request_id import get_current_request_id

logger = logging.getLogger("platform_common.errors")

# The "code" values of the contract (ErrorBody.code in docs/openapi/*.yaml).
# A test in every service checks that this set and the contract stay identical.
ERROR_CODES = frozenset(
    {
        "validation_error",
        "not_authenticated",
        "permission_denied",
        "not_found",
        "method_not_allowed",
        "conflict",
        "unsupported_media_type",
        "personal_data_detected",
        "quota_exceeded",
        "rate_limited",
        "internal_error",
        "service_unavailable",
    }
)


# ---------------------------------------------------------------------
# Exceptions for cases DRF has no class for. Raise them in views:
#     raise Conflict("Only pending sources can be approved.")
#     raise QuotaExceeded(details={"limit": 1000})
# ---------------------------------------------------------------------
class ApiError(exceptions.APIException):
    """Base class: an error with its own contract code and optional details."""

    error_code = "internal_error"

    def __init__(self, message: str | None = None, details: dict | None = None):
        super().__init__(detail=message)
        self.details = details or {}


class Conflict(ApiError):
    status_code = status.HTTP_409_CONFLICT
    error_code = "conflict"
    default_detail = "This action is not allowed in the current state."


class PersonalDataDetected(ApiError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    error_code = "personal_data_detected"
    default_detail = "The content still contains personal data."


class QuotaExceeded(ApiError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    error_code = "quota_exceeded"
    default_detail = "The plan limit has been reached."


class ServiceUnavailable(ApiError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    error_code = "service_unavailable"
    default_detail = "A required service is not responding. Please try again later."


# DRF exception class -> contract code (checked in this order)
_DRF_CODES: list[tuple[type[exceptions.APIException], str]] = [
    (exceptions.ValidationError, "validation_error"),
    (exceptions.ParseError, "validation_error"),
    (exceptions.NotAuthenticated, "not_authenticated"),
    (exceptions.AuthenticationFailed, "not_authenticated"),
    (exceptions.PermissionDenied, "permission_denied"),
    (exceptions.NotFound, "not_found"),
    (exceptions.MethodNotAllowed, "method_not_allowed"),
    (exceptions.UnsupportedMediaType, "unsupported_media_type"),
    (exceptions.Throttled, "rate_limited"),
]

INTERNAL_ERROR_MESSAGE = "Something went wrong on our side. Please try again later."


def error_body(code: str, message: str, details: dict | None = None, request=None) -> dict:
    """The JSON body of an error response."""
    request_id = get_current_request_id() or getattr(request, "request_id", None) or ""
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        }
    }


def _code_for(exc: exceptions.APIException) -> str:
    if isinstance(exc, ApiError):
        return exc.error_code
    for exc_class, code in _DRF_CODES:
        if isinstance(exc, exc_class):
            return code
    # Any other DRF error: 5xx -> internal_error, 4xx -> validation_error
    return "internal_error" if exc.status_code >= 500 else "validation_error"


def _validation_details(detail) -> dict:
    """DRF gives {field: [messages]}, or a list / string for errors not tied to a field."""
    if isinstance(detail, dict):
        return detail
    if isinstance(detail, list):
        return {"non_field_errors": detail}
    return {"non_field_errors": [detail]}


def exception_handler(exc, context):
    """DRF's EXCEPTION_HANDLER: turns every exception into the contract's error format."""
    # Django's own exceptions -> their DRF equivalents (DRF's default handler does the same)
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied()

    set_rollback()  # undo the database changes of this request (ATOMIC_REQUESTS)

    if not isinstance(exc, exceptions.APIException):
        # A bug or an outage: full details go to the log only, never to the caller
        logger.error("Unhandled error in %s", _view_name(context), exc_info=exc)
        return Response(
            error_body("internal_error", INTERNAL_ERROR_MESSAGE),
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    code = _code_for(exc)
    status_code = exc.status_code
    headers = {}

    if code == "validation_error" and isinstance(exc, exceptions.ValidationError):
        message, details = "Invalid input.", _validation_details(exc.detail)
    else:
        message = str(exc.detail) if isinstance(exc.detail, str) else str(exc.default_detail)
        details = getattr(exc, "details", {})

    if code == "not_authenticated":
        # DRF answers 403 when no login method is configured; the contract says 401
        status_code = status.HTTP_401_UNAUTHORIZED
        if getattr(exc, "auth_header", None):
            headers["WWW-Authenticate"] = exc.auth_header
    if code == "internal_error":
        message = INTERNAL_ERROR_MESSAGE
    if getattr(exc, "wait", None) is not None:
        headers["Retry-After"] = str(math.ceil(exc.wait))

    return Response(error_body(code, message, details), status=status_code, headers=headers)


def _view_name(context) -> str:
    view = (context or {}).get("view")
    return type(view).__name__ if view is not None else "unknown view"


# ---------------------------------------------------------------------
# Django error pages (used when DEBUG is off) for URLs that are not DRF views
# ---------------------------------------------------------------------
def page_not_found(request, exception=None):
    """handler404: an unknown URL."""
    return JsonResponse(error_body("not_found", "Not found.", request=request), status=404)


def server_error(request):
    """handler500: an unexpected error outside DRF (Django logs the details itself)."""
    return JsonResponse(
        error_body("internal_error", INTERNAL_ERROR_MESSAGE, request=request), status=500
    )
