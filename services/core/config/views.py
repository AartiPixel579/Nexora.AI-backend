"""Views shared by every service (B03 template)."""

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET


@require_GET
async def health(request):
    """Liveness check used by Docker: "this service is running".

    An async view on purpose: it proves the service runs under ASGI (Uvicorn).
    It does not touch the database, so a slow database never marks the
    service as dead.
    """
    return JsonResponse({"status": "ok", "service": settings.SERVICE_NAME})
