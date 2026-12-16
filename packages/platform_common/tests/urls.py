"""URLs used ONLY by platform-common's tests."""

from django.http import JsonResponse
from django.urls import path
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from platform_common.request_id import get_current_request_id
from platform_common.tenancy.context import get_current_tenant, set_current_tenant
from platform_common.tenancy.service_token import ServiceTokenAuthentication
from platform_common.user_token import ADMINS, HasRole, UserTokenAuthentication


def _context():
    tenant_id = get_current_tenant()
    return {
        "request_id": get_current_request_id(),
        "tenant_id": str(tenant_id) if tenant_id else None,
    }


class InternalPingView(APIView):
    """An internal endpoint: only other services (with a valid token) may call it."""

    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({"caller": request.user.service, **_context()})


class DashboardPingView(APIView):
    """A dashboard endpoint for owners and admins (decision 0023)."""

    authentication_classes = [UserTokenAuthentication]
    permission_classes = [HasRole.of(*ADMINS)]

    def get(self, request):
        return Response({"user": str(request.user.id), "role": request.user.role, **_context()})


def echo_context(request):
    """Shows what the view sees during the request."""
    return JsonResponse({**_context(), "request_attr": request.request_id})


async def echo_context_async(request):
    """Same, as an async view."""
    return JsonResponse({**_context(), "request_attr": request.request_id})


def crash(request):
    """Sets a tenant and then fails: the middleware must still clean up."""
    set_current_tenant("33333333-3333-3333-3333-333333333333")
    raise RuntimeError("view crashed")


urlpatterns = [
    path("internal/ping/", InternalPingView.as_view()),
    path("dashboard/ping/", DashboardPingView.as_view()),
    path("echo/", echo_context),
    path("echo-async/", echo_context_async),
    path("crash/", crash),
]
