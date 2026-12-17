"""Checking a client's API key for another service (decision 0010).

    POST /internal/v1/api-keys/verify   (service token; chat, forms, voice)

chat, forms and voice accept the clients' API keys too, but the keys live in core's
database. They send the key here; core runs exactly the same checks as for its own key
logins (check_key) and answers with the key's tenant. No caching on the caller's side: a
revoked key is refused at once everywhere.
"""

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from api_keys.authentication import check_key
from api_keys.models import ApiKey
from platform_common.tenancy.service_token import ServiceIdentity, ServiceTokenAuthentication


class IsService(BasePermission):
    """Any of our services (a valid service token); the tenant comes from the key."""

    message = "A service token is needed."

    def has_permission(self, request, view) -> bool:
        return isinstance(request.user, ServiceIdentity)


class VerifyApiKeyRequestSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=200, trim_whitespace=False)
    type = serializers.ChoiceField(choices=ApiKey.Type.choices)
    origin = serializers.CharField(
        max_length=500, required=False, allow_null=True, allow_blank=True
    )


class VerifiedApiKeySerializer(serializers.Serializer):
    tenant_id = serializers.UUIDField()
    api_key_id = serializers.UUIDField()
    type = serializers.ChoiceField(choices=ApiKey.Type.choices)


class InternalVerifyApiKeyView(GenericAPIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsService]
    serializer_class = VerifyApiKeyRequestSerializer

    @extend_schema(
        operation_id="internal_api_keys_verify",
        request=VerifyApiKeyRequestSerializer,
        responses={200: VerifiedApiKeySerializer},
    )
    def post(self, request):
        body = VerifyApiKeyRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        api_key = check_key(data["key"], data["type"], data.get("origin"))
        return Response(
            {"tenant_id": api_key.tenant_id, "api_key_id": api_key.id, "type": api_key.type}
        )
