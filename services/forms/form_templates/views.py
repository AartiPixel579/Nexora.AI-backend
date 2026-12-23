"""Form template endpoints for dashboard users (B26 part 1), as in docs/openapi/forms.yaml.

Read (every role):     GET /v1/forms/templates, GET /v1/forms/templates/{id}
Manage (owner, admin): POST /v1/forms/templates, POST .../upload-url,
                       PATCH / DELETE .../{id} (archive; ?permanent=true deletes an archived
                       one), POST .../{id}/restore, GET .../{id}/document

Every change is recorded in core's audit log (form_template.created / updated / archived /
restored / deleted; decision 0024 point 5): sent after the commit, in the background, with
retries (platform_common.audit). Never customer data: who, which template, name, version.

Logins are core's access tokens, checked here (decision 0023). A secret API key for the two
GET endpoints comes with core's key check (B11, B26 part 3).
Every view runs in one database transaction (ATOMIC_REQUESTS) as the user's tenant
(Row-Level Security), so another tenant's template is simply "not found".
"""

import threading

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from form_templates import storage
from form_templates.fields import FieldListInvalid, check_fields
from form_templates.models import FormTemplate, FormTemplateVersion
from form_templates.serializers import (
    CreateTemplateSerializer,
    DownloadUrlSerializer,
    FormTemplateSerializer,
    TemplateFilterSerializer,
    UpdateTemplateSerializer,
    UploadRequestSerializer,
    UploadUrlSerializer,
)
from platform_common import audit
from platform_common.errors import Conflict
from platform_common.pagination import PagePagination
from platform_common.user_token import ADMINS, ALL_ROLES, HasRole, UserTokenAuthentication

Status = FormTemplate.Status
NOT_FOUND = "Form template not found."


class _TemplateView(GenericAPIView):
    authentication_classes = [UserTokenAuthentication]
    serializer_class = FormTemplateSerializer
    read_roles = ALL_ROLES

    def get_permissions(self):
        roles = self.read_roles if self.request.method == "GET" else ADMINS
        return [HasRole.of(*roles)()]


def _validated(serializer_class, request) -> tuple[dict, list[dict] | None]:
    """The request's attributes and its cleaned field list, or one 400 with every error."""
    serializer = serializer_class(data=request.data)
    errors = {} if serializer.is_valid() else dict(serializer.errors)
    data = dict(serializer.validated_data) if not errors else {}
    fields = None
    if "fields" in request.data:
        errors.pop("fields", None)
        try:
            fields = check_fields(request.data["fields"])
        except FieldListInvalid as exc:
            errors.update(exc.details)
    if errors:
        raise ValidationError(errors)
    return data, fields


def _check_upload(request, object_key: str) -> storage.UploadedFile:
    try:
        return storage.check_upload(request.user.tenant_id, object_key)
    except storage.UploadProblem as exc:
        raise ValidationError({"document_object_key": [str(exc)]}) from exc


def _use_upload(upload: storage.UploadedFile, template: FormTemplate) -> None:
    """Copy the upload into the folder of the template's current version."""
    template.document_object_key = storage.store_for_version(
        upload, template.tenant_id, template.id, template.version
    )
    template.document_file_name = upload.file_name
    # The upload itself is removed only once the database has saved the template
    transaction.on_commit(lambda: storage.delete_object(upload.object_key), robust=True)


def _save_version(template: FormTemplate, user) -> None:
    FormTemplateVersion.objects.create(
        tenant_id=template.tenant_id,
        template=template,
        version=template.version,
        name=template.name,
        fields=template.fields,
        document_object_key=template.document_object_key,
        document_file_name=template.document_file_name,
        created_by=user.id,
    )


def _get_template(template_id, *, for_update: bool = False) -> FormTemplate:
    templates = FormTemplate.objects.all()
    if for_update:
        # Locks the row until the end of the request: two admins changing the template at
        # the same moment get versions n+1 and n+2, never the same number twice
        templates = templates.select_for_update()
    template = templates.filter(id=template_id).first()
    if template is None:
        raise NotFound(NOT_FOUND)
    return template


def _conflict(message: str, reason: str, **details) -> Conflict:
    """409 with details.reason (forms.yaml TemplateConflict)."""
    return Conflict(message, details={"reason": reason, **details})


def _audit(request, action: str, template: FormTemplate, **metadata) -> None:
    """form_template.<action> in core's audit log, once the change is saved."""
    event = audit.event(
        f"form_template.{action}",
        actor=audit.user(request.user.id),
        target=("form_template", template.id),
        metadata={"name": template.name, "version": template.version, **metadata},
    )
    tenant_id = template.tenant_id
    # After the commit (never for a rolled-back change); in the background, so a slow or
    # unreachable core never slows the dashboard down (the client retries and logs)
    transaction.on_commit(
        lambda: threading.Thread(target=audit.send, args=(tenant_id, event), daemon=True).start(),
        robust=True,
    )


def _ok(template: FormTemplate, code: int = status.HTTP_200_OK) -> Response:
    return Response(FormTemplateSerializer(template).data, status=code)


# ---------------------------------------------------------------------
# /v1/forms/templates
# ---------------------------------------------------------------------
class TemplateListView(_TemplateView):
    pagination_class = PagePagination

    @extend_schema(
        operation_id="forms_templates_list",
        parameters=[OpenApiParameter("status", str, enum=Status.values)],
        responses={200: FormTemplateSerializer(many=True)},
    )
    def get(self, request):
        filters = TemplateFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        # No tenant filter needed: Row-Level Security only returns this tenant's templates
        templates = FormTemplate.objects.order_by("-created_at", "-id")  # newest first
        if filters.validated_data.get("status"):
            templates = templates.filter(status=filters.validated_data["status"])
        page = self.paginate_queryset(templates)
        return self.get_paginated_response(FormTemplateSerializer(page, many=True).data)

    @extend_schema(
        operation_id="forms_templates_create",
        request=CreateTemplateSerializer,
        responses={201: FormTemplateSerializer},
    )
    def post(self, request):
        data, fields = _validated(CreateTemplateSerializer, request)
        upload = None
        if data.get("document_object_key"):
            upload = _check_upload(request, data["document_object_key"])

        template = FormTemplate.objects.create(
            tenant_id=request.user.tenant_id,
            name=data["name"],
            description=data.get("description") or None,
            fields=fields,
            created_by=request.user.id,
        )
        if upload is not None:
            _use_upload(upload, template)
            template.save(update_fields=["document_object_key", "document_file_name"])
        _save_version(template, request.user)
        _audit(request, "created", template)
        return _ok(template, status.HTTP_201_CREATED)


class TemplateUploadUrlView(_TemplateView):
    @extend_schema(
        operation_id="forms_templates_upload_url",
        request=UploadRequestSerializer,
        responses={200: UploadUrlSerializer},
    )
    def post(self, request):
        """A link to upload the template's PDF/DOCX; then create or change the template."""
        serializer = UploadRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        name = storage.safe_file_name(data["file_name"], data["content_type"])
        key = storage.upload_key(request.user.tenant_id, name)
        url = storage.create_upload_url(key, data["content_type"], data["size_bytes"])
        return Response(
            {
                "upload_url": url,
                "object_key": key,
                "expires_in": settings.FORMS_UPLOAD_URL_SECONDS,
            }
        )


# ---------------------------------------------------------------------
# /v1/forms/templates/{id}
# ---------------------------------------------------------------------
class TemplateDetailView(_TemplateView):
    @extend_schema(operation_id="forms_templates_get", responses={200: FormTemplateSerializer})
    def get(self, request, id):
        return _ok(_get_template(id))

    @extend_schema(
        operation_id="forms_templates_update",
        request=UpdateTemplateSerializer,
        responses={200: FormTemplateSerializer},
    )
    def patch(self, request, id):
        """Every change is a new version; submissions keep the version they began with."""
        data, fields = _validated(UpdateTemplateSerializer, request)
        template = _get_template(id, for_update=True)
        if template.status == Status.ARCHIVED:
            raise _conflict("An archived template cannot be changed. Restore it first.", "archived")
        upload = None
        if data.get("document_object_key"):
            upload = _check_upload(request, data["document_object_key"])

        template.version += 1
        if "name" in data:
            template.name = data["name"]
        if "description" in data:
            template.description = data["description"] or None
        if fields is not None:
            template.fields = fields  # replaces the whole list
        if upload is not None:
            _use_upload(upload, template)
        elif "document_object_key" in data:  # null: the template has no document any more
            template.document_object_key = template.document_file_name = None
        # Without document_object_key the new version keeps the previous version's file
        template.save()
        _save_version(template, request.user)
        _audit(request, "updated", template)
        return _ok(template)

    @extend_schema(
        operation_id="forms_templates_archive",
        parameters=[OpenApiParameter("permanent", str, enum=["true"])],
        responses={204: None},
    )
    def delete(self, request, id):
        """Archive (no new submissions; existing ones keep working), or with
        ?permanent=true delete an archived template for good."""
        permanent = request.query_params.get("permanent")
        if permanent is not None and permanent != "true":
            raise ValidationError({"permanent": ['Only "true" is allowed.']})
        template = _get_template(id, for_update=True)
        if permanent:
            return self._delete_permanently(request, template)
        if template.status == Status.ARCHIVED:
            raise _conflict("The template is already archived.", "already_archived")
        template.status = Status.ARCHIVED
        template.archived_at = timezone.now()
        template.save(update_fields=["status", "archived_at", "updated_at"])
        _audit(request, "archived", template)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _delete_permanently(self, request, template: FormTemplate) -> Response:
        if template.status != Status.ARCHIVED:
            raise _conflict("Archive the template first.", "not_archived")
        # B26 part 2: not while submissions exist ->
        #   _conflict("The template still has N submissions.", "has_submissions", submissions=N)
        versions = template.versions.count()
        _audit(request, "deleted", template, versions=versions)
        folder = storage.template_prefix(template.tenant_id, template.id)
        template.delete()  # its versions go with it (CASCADE)
        # Files only once the database change is saved; failures are retried later
        transaction.on_commit(lambda: storage.delete_folder(folder), robust=True)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TemplateRestoreView(_TemplateView):
    @extend_schema(
        operation_id="forms_templates_restore",
        request=None,
        responses={200: FormTemplateSerializer},
    )
    def post(self, request, id):
        """Active again, with the same version; then it can be changed as usual."""
        template = _get_template(id, for_update=True)
        if template.status != Status.ARCHIVED:
            raise _conflict("The template is already active.", "already_active")
        template.status = Status.ACTIVE
        template.archived_at = None
        template.save(update_fields=["status", "archived_at", "updated_at"])
        _audit(request, "restored", template)
        return _ok(template)


class TemplateDocumentView(_TemplateView):
    read_roles = ADMINS

    @extend_schema(operation_id="forms_templates_document", responses={200: DownloadUrlSerializer})
    def get(self, request, id):
        """A short-lived link to the uploaded PDF/DOCX (also for archived templates)."""
        template = _get_template(id)
        if not template.document_object_key:
            raise NotFound("This template has no document.")
        url = storage.create_download_url(
            template.document_object_key, template.document_file_name or "document"
        )
        return Response({"download_url": url, "expires_in": settings.FORMS_DOWNLOAD_URL_SECONDS})
