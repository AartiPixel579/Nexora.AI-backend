"""The notification bell (decision 0028): GET /v1/notifications, POST /v1/notifications/read.

Every logged-in user; each sees only what is meant for their role and their own things, in
their own tenant (Row-Level Security). Dashboard login only (no API keys).
"""

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.authentication import JWTAuthentication
from accounts.models import User
from accounts.permissions import HasRole
from notifications import services
from notifications.serializers import NotificationsSerializer

EVERYONE = tuple(User.Role.values)


class NotificationsView(GenericAPIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [HasRole.of(*EVERYONE)]
    serializer_class = NotificationsSerializer

    def get(self, request):
        count, items = services.summary(request.user)
        body = {"count": count, "items": [vars(item) for item in items]}
        return Response(NotificationsSerializer(body).data)


class ReadView(GenericAPIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [HasRole.of(*EVERYONE)]

    @extend_schema(request=None, responses={204: None})
    def post(self, request):
        """Mark all news as read (things to do stay until they are handled)."""
        services.mark_read(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)
