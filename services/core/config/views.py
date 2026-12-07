"""Views shared by every service (B03 template)."""

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET


@transaction.non_atomic_requests  # async views cannot be atomic; this one uses no database
@require_GET
async def health(request):
    """Liveness check used by Docker: "this service is running".

    An async view on purpose: it proves the service runs under ASGI (Uvicorn).
    It does not touch the database, so a slow database never marks the
    service as dead.
    """
    return JsonResponse({"status": "ok", "service": settings.SERVICE_NAME})
