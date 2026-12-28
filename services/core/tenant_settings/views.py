"""Tenant settings endpoints (B12), exactly as in docs/openapi/core.yaml.

GET   /v1/tenant/settings                              all logged-in roles
PATCH /v1/tenant/settings                              owner, admin (new version)
POST  /v1/tenant/logo-upload-url                       owner, admin
GET   /v1/tenant/settings/versions                     owner, admin (newest first)
GET   /v1/tenant/settings/versions/{version}           owner, admin
POST  /v1/tenant/settings/versions/{version}/rollback  owner, admin (new version)
GET   /v1/widget/config                                publishable key + allowed website
GET   /internal/v1/tenant/settings                     other services (service token), cached

B12 "Done when": settings can be changed and rolled back; chat-service can fetch them
with a service token.
"""

from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from accounts.permissions import ALL_ROLES, OWNER, HasPermission, HasRole
from api_keys.authentication import PublishableKeyAuthentication
from api_keys.permissions import IsPublishableKey
from audit.record import record
from knowledge.serializers import UploadUrlSerializer
from platform_common.pagination import PagePagination
from platform_common.tenancy.service_token import ServiceIdentity, ServiceTokenAuthentication
from tenant_settings import logo, services
from tenant_settings.models import TenantSettingsVersion
from tenant_settings.serializers import (
    LogoUploadRequestSerializer,
    PublicWidgetConfigSerializer,
    RollbackRequestSerializer,
    SettingsVersionSerializer,
    SettingsVersionSummarySerializer,
    TenantSettingsSerializer,
    UpdateTenantSettingsSerializer,
    settings_body,
)
from tenants.models import Tenant


def _settings_response(row, code=status.HTTP_200_OK) -> Response:
    return Response(TenantSettingsSerializer(settings_body(row)).data, status=code)


class TenantSettingsView(GenericAPIView):
    serializer_class = UpdateTenantSettingsSerializer

    def get_permissions(self):
        if self.request.method == "GET":  # everyone reads the settings
            return [HasRole.of(*ALL_ROLES)()]
        return [HasPermission.of("branding.edit")()]

    @extend_schema(responses={200: TenantSettingsSerializer})
    def get(self, request):
        return _settings_response(services.current(request.user.tenant))

    @extend_schema(responses={200: TenantSettingsSerializer})
    def patch(self, request):
        """Change settings: a new version. expected_version must be the current one (409)."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if "crawl" in data and request.user.role != OWNER:
            # Website reading limits: the owner only (decision 0025); nothing is saved
            raise PermissionDenied("Only the owner can change the website reading limits.")
        if "show_sources" in data and request.user.role != OWNER:
            # Sources under answers in the chat: the owner only (decision 0032)
            raise PermissionDenied("Only the owner can choose whether the chat shows sources.")
        expected = data.pop("expected_version")
        note = data.pop("change_note", None)

        new_logo = data.get("logo_object_key")
        if new_logo and new_logo != services.current(request.user.tenant).settings.get(
            "logo_object_key"
        ):
            try:
                logo.check_logo(request.user.tenant_id, new_logo)
            except logo.LogoProblem as exc:
                raise DRFValidationError({"logo_object_key": [str(exc)]}) from exc

        row = services.change(
            request.user.tenant,
            expected_version=expected,
            changes=data,
            user=request.user,
            note=note,
        )
        record(
            request,
            "tenant_settings.updated",
            target=("tenant_settings", row.version),
            metadata={"fields": sorted(data), "version": row.version},
        )
        return _settings_response(row)


class LogoUploadUrlView(GenericAPIView):
    permission_classes = [HasPermission.of("branding.edit")]
    serializer_class = LogoUploadRequestSerializer

    @extend_schema(responses={200: UploadUrlSerializer})
    def post(self, request):
        """A link to upload the logo straight to file storage (PUT, max 2 MB)."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        object_key = logo.logo_key(request.user.tenant_id, data["content_type"])
        body = {
            "upload_url": logo.create_upload_url(
                object_key, data["content_type"], data["size_bytes"]
            ),
            "object_key": object_key,
            "expires_in": settings.KNOWLEDGE_UPLOAD_URL_SECONDS,
        }
        return Response(UploadUrlSerializer(body).data)


class SettingsVersionListView(GenericAPIView):
    permission_classes = [HasPermission.of("branding.edit")]
    serializer_class = SettingsVersionSummarySerializer
    pagination_class = PagePagination

    @extend_schema(operation_id="tenant_settings_versions_list")
    def get(self, request):
        services.current(request.user.tenant)  # version 1 exists even if never changed
        rows = TenantSettingsVersion.objects.select_related("created_by").order_by("-version")
        page = self.paginate_queryset(rows)
        return self.get_paginated_response(SettingsVersionSummarySerializer(page, many=True).data)


def _version(version: int) -> TenantSettingsVersion:
    row = TenantSettingsVersion.objects.select_related("created_by").filter(version=version)
    row = row.first()
    if row is None:
        raise NotFound("This settings version does not exist.")
    return row


class SettingsVersionDetailView(GenericAPIView):
    permission_classes = [HasPermission.of("branding.edit")]
    serializer_class = SettingsVersionSerializer

    @extend_schema(operation_id="tenant_settings_versions_get")
    def get(self, request, version):
        services.current(request.user.tenant)
        return Response(SettingsVersionSerializer(_version(version)).data)


class RollbackView(GenericAPIView):
    permission_classes = [HasPermission.of("branding.edit")]
    serializer_class = RollbackRequestSerializer

    @extend_schema(responses={200: TenantSettingsSerializer})
    def post(self, request, version):
        """Make an older version live again (no new version; the history stays as it is)."""
        serializer = self.get_serializer(data=request.data or {})
        serializer.is_valid(raise_exception=True)
        before = services.current(request.user.tenant).version
        row = services.rollback(request.user.tenant, version=version)
        if row is None:
            raise NotFound("This settings version does not exist.")
        record(
            request,
            "tenant_settings.rolled_back",
            target=("tenant_settings", row.version),
            metadata={"to_version": version, "from_version": before},
        )
        return _settings_response(row, status.HTTP_200_OK)


class WidgetConfigView(GenericAPIView):
    authentication_classes = [PublishableKeyAuthentication]
    permission_classes = [IsPublishableKey]
    serializer_class = PublicWidgetConfigSerializer

    def get(self, request):
        """Public branding for the website widget (publishable key + allowed website)."""
        body = settings_body(services.current(request.user.tenant))
        body["allowed_domains"] = list(request.user.api_key.allowed_domains)
        if body["avatar"] == "mascot":
            body["logo_url"] = None  # the widget shows the mascot; the logo stays saved (0039)
        return Response(PublicWidgetConfigSerializer(body).data)


class IsServiceWithTenant(BasePermission):
    message = "A service token with a tenant is needed."

    def has_permission(self, request, view) -> bool:
        caller = request.user
        return isinstance(caller, ServiceIdentity) and caller.tenant_id is not None


class InternalTenantSettingsView(GenericAPIView):
    """For chat, voice, forms, the ingestion worker. Cached in Redis; every change clears
    the cache, so a caller never gets settings older than the last change."""

    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsServiceWithTenant]
    serializer_class = TenantSettingsSerializer

    def get(self, request):
        tenant = Tenant.objects.filter(id=request.user.tenant_id).first()
        if tenant is None:
            raise NotFound("Tenant not found.")
        body = services.cached_for_services(
            tenant, lambda row: TenantSettingsSerializer(settings_body(row)).data
        )
        return Response(body)
