"""URLs used ONLY by test_errors.py: views that fail in different ways."""

from django.http import Http404
from django.urls import path
from rest_framework import exceptions, serializers
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle
from rest_framework.views import APIView

from platform_common.errors import Conflict, PersonalDataDetected, QuotaExceeded


class NameSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=5)


class ValidateView(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        NameSerializer(data=request.data).is_valid(raise_exception=True)
        return Response({"ok": True})


class RaiseView(APIView):
    """Raises the exception chosen by the URL."""

    authentication_classes = []
    permission_classes = []

    errors = {
        "not-logged-in": exceptions.NotAuthenticated(),
        "forbidden": exceptions.PermissionDenied(),
        "missing": exceptions.NotFound(),
        "django-404": Http404("secret internal text"),
        "conflict": Conflict("Only pending sources can be approved."),
        "personal-data": PersonalDataDetected(details={"fields": ["answer"]}),
        "quota": QuotaExceeded(),
        "list-error": exceptions.ValidationError(["Pick a file or a URL."]),
        "bug": RuntimeError("password=hunter2 in a stack trace"),
    }

    def get(self, request, kind):
        raise self.errors[kind]


class AlwaysThrottle(BaseThrottle):
    def allow_request(self, request, view):
        return False

    def wait(self):
        return 7.2


class ThrottledView(APIView):
    authentication_classes = []
    permission_classes = []
    throttle_classes = [AlwaysThrottle]

    def get(self, request):
        return Response({"ok": True})


urlpatterns = [
    path("validate/", ValidateView.as_view()),
    path("raise/<str:kind>/", RaiseView.as_view()),
    path("throttled/", ThrottledView.as_view()),
]

handler404 = "platform_common.errors.page_not_found"
handler500 = "platform_common.errors.server_error"
