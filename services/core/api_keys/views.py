"""API key endpoints (B11), exactly as in docs/openapi/core.yaml. Owner and admin only.

GET   /v1/api-keys                 list (never the full key)
POST  /v1/api-keys                 create -> the full key, shown only in this response
PATCH /v1/api-keys/{id}            rename / change allowed domains
POST  /v1/api-keys/{id}/rotate     new key, the old one is revoked
POST  /v1/api-keys/{id}/revoke     revoke (twice -> 409)

Every view runs as the user's tenant (Row-Level Security): another company's key is
simply "not found".
"""

from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.permissions import HasPermission
from api_keys.keys import create_key
from api_keys.models import ApiKey
from api_keys.serializers import (
    ApiKeyFilterSerializer,
    ApiKeySerializer,
    ApiKeyWithSecretSerializer,
    CreateApiKeySerializer,
    UpdateApiKeySerializer,
)
from audit.record import record
from platform_common.errors import Conflict
from platform_common.pagination import PagePagination


def _get_key(key_id, *, for_update: bool = False) -> ApiKey:
    keys = ApiKey.objects.select_related("created_by")
    if for_update:
        keys = keys.select_for_update(of=("self",))
    api_key = keys.filter(id=key_id).first()
    if api_key is None:
        raise NotFound("API key not found.")
    return api_key


def _with_secret(api_key: ApiKey, key: str) -> Response:
    body = {"api_key": ApiKeySerializer(api_key).data, "key": key}
    return Response(ApiKeyWithSecretSerializer(body).data, status=status.HTTP_201_CREATED)


class ApiKeyListView(GenericAPIView):
    permission_classes = [HasPermission.of("api_keys.manage")]
    serializer_class = ApiKeySerializer
    pagination_class = PagePagination

    @extend_schema(
        parameters=[
            OpenApiParameter("type", str, enum=ApiKey.Type.values),
            OpenApiParameter("include_revoked", bool),
        ],
        responses={200: ApiKeySerializer(many=True)},
    )
    def get(self, request):
        filters = ApiKeyFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        keys = ApiKey.objects.select_related("created_by").order_by("-created_at", "-id")
        if filters.validated_data.get("type"):
            keys = keys.filter(type=filters.validated_data["type"])
        if not filters.validated_data["include_revoked"]:
            keys = keys.filter(revoked_at__isnull=True)
        page = self.paginate_queryset(keys)
        return self.get_paginated_response(ApiKeySerializer(page, many=True).data)

    @extend_schema(request=CreateApiKeySerializer, responses={201: ApiKeyWithSecretSerializer})
    def post(self, request):
        serializer = CreateApiKeySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        api_key, key = create_key(
            tenant=request.user.tenant,
            key_type=data["type"],
            name=data["name"],
            allowed_domains=data.get("allowed_domains", []),
            created_by=request.user,
        )
        record(
            request,
            "api_key.created",
            target=("api_key", api_key.id),
            metadata={"type": api_key.type},
        )
        return _with_secret(api_key, key)


class ApiKeyDetailView(GenericAPIView):
    permission_classes = [HasPermission.of("api_keys.manage")]
    serializer_class = UpdateApiKeySerializer

    @extend_schema(responses={200: ApiKeySerializer})
    def patch(self, request, id):
        api_key = _get_key(id, for_update=True)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if api_key.is_revoked:
            raise Conflict("A revoked key cannot be changed.")
        if "allowed_domains" in data:
            if api_key.type != ApiKey.Type.PUBLISHABLE:
                raise DRFValidationError(
                    {"allowed_domains": ["Only publishable keys have allowed domains."]}
                )
            api_key.allowed_domains = data["allowed_domains"]
        if "name" in data:
            api_key.name = data["name"]
        api_key.save(update_fields=["name", "allowed_domains"])
        record(
            request,
            "api_key.updated",
            target=("api_key", api_key.id),
            metadata={"fields": sorted(data)},
        )
        return Response(ApiKeySerializer(api_key).data)


class RotateApiKeyView(GenericAPIView):
    permission_classes = [HasPermission.of("api_keys.manage")]
    serializer_class = ApiKeyWithSecretSerializer

    @extend_schema(request=None, responses={201: ApiKeyWithSecretSerializer})
    def post(self, request, id):
        """A new key with the same name, type and domains; the old one stops working now."""
        old = _get_key(id, for_update=True)
        if old.is_revoked:
            raise Conflict("A revoked key cannot be rotated. Create a new key instead.")
        new, key = create_key(
            tenant=request.user.tenant,
            key_type=old.type,
            name=old.name,
            allowed_domains=old.allowed_domains,
            created_by=request.user,
        )
        old.revoked_at = timezone.now()
        old.replaced_by = new
        old.save(update_fields=["revoked_at", "replaced_by"])
        record(
            request,
            "api_key.rotated",
            target=("api_key", old.id),
            metadata={"new_key_id": str(new.id)},
        )
        return _with_secret(new, key)


class RevokeApiKeyView(GenericAPIView):
    permission_classes = [HasPermission.of("api_keys.manage")]
    serializer_class = ApiKeySerializer

    @extend_schema(request=None, responses={200: ApiKeySerializer})
    def post(self, request, id):
        api_key = _get_key(id, for_update=True)
        if api_key.is_revoked:
            raise Conflict("This key is already revoked.")
        api_key.revoked_at = timezone.now()
        api_key.save(update_fields=["revoked_at"])
        record(request, "api_key.revoked", target=("api_key", api_key.id))
        return Response(ApiKeySerializer(api_key).data)
