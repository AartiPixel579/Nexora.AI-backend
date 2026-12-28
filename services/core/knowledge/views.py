"""Knowledge source endpoints for dashboard users (B13), as in docs/openapi/core.yaml.

Read (+ viewer):          GET /v1/knowledge-sources, GET /v1/knowledge-sources/{id}
Edit (owner, admin,       POST /v1/knowledge-sources, POST .../upload-url,
      knowledge_editor):  PATCH .../{id}, POST .../{id}/new-version,
                          POST .../{id}/requests (delete, make an older version live: 0027)
Review (owner, admin):    POST .../{id}/approve, POST .../{id}/reject,
                          POST .../{id}/requests/{request_id}/approve | reject

A secret API key (B11) may list, read, add (incl. upload-url) and start new versions,
as in the contract; it can never approve, reject, change or delete.

Every view runs in one database transaction (ATOMIC_REQUESTS) as the user's tenant
(Row-Level Security), so another tenant's source is simply "not found".
Jobs for the worker are sent after the transaction is committed (knowledge/jobs.py).
"""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.authentication import JWTAuthentication
from accounts.models import User
from accounts.permissions import HasPermission
from api_keys.authentication import SecretKeyAuthentication
from api_keys.permissions import IsSecretKey
from audit.record import record
from knowledge import jobs, storage, versions
from knowledge import requests as source_requests
from knowledge.models import KnowledgeSource, KnowledgeSourceRequest, KnowledgeSourceVersion
from knowledge.serializers import (
    CreateRequestSerializer,
    CreateSourceSerializer,
    KnowledgeSourceSerializer,
    NewVersionSerializer,
    RejectSerializer,
    SourceFilterSerializer,
    SourcePreviewSerializer,
    SourceVersionSerializer,
    UpdateSourceSerializer,
    UploadRequestSerializer,
    UploadUrlSerializer,
    version_body,
)
from platform_common.errors import Conflict
from platform_common.pagination import PagePagination

Status = KnowledgeSource.Status
Type = KnowledgeSource.Type

EDITORS = (User.Role.OWNER, User.Role.ADMIN, User.Role.KNOWLEDGE_EDITOR)
READERS = (*EDITORS, User.Role.VIEWER)
# Dashboard login or a secret API key (contract: userJwt or secretApiKey)
USER_OR_SECRET_KEY = [JWTAuthentication, SecretKeyAuthentication]
# For Swagger: methods of those views that accept only a dashboard login
USER_ONLY = [{"userJwt": []}]


def _created_by(request):
    """The user who did it; None when a company's API key did it."""
    return request.user if isinstance(request.user, User) else None


def _check_upload(request, object_key: str, field: str = "object_key") -> storage.UploadedFile:
    try:
        return storage.check_upload(request.user.tenant_id, object_key)
    except storage.UploadProblem as exc:
        raise DRFValidationError({field: [str(exc)]}) from exc


def _use_upload(upload: storage.UploadedFile, source: KnowledgeSource) -> None:
    """Move the upload into the source's folder for its current version."""
    source.object_key = storage.store_original(upload, source.tenant_id, source.id, source.version)
    source.file_name = upload.file_name
    source.content_type = upload.content_type
    source.size_bytes = upload.size_bytes
    # The upload itself is removed only once the database has saved the source
    transaction.on_commit(lambda: storage.delete_upload(upload.object_key), robust=True)


def _get_source(source_id, *, for_update: bool = False) -> KnowledgeSource:
    sources = KnowledgeSource.objects.select_related("created_by", "approved_by")
    if for_update:
        # Locks the row until the end of the request: two admins approving at the
        # same moment cannot queue the job twice
        sources = sources.select_for_update(of=("self",))
    source = sources.filter(id=source_id).first()
    if source is None:
        raise NotFound("Knowledge source not found.")
    return source


def _context(sources) -> dict:
    return {
        "records": versions.current_records(sources),
        "requests": source_requests.latest(sources),
    }


def _ok(source: KnowledgeSource, code: int = status.HTTP_200_OK) -> Response:
    context = _context([source])
    return Response(KnowledgeSourceSerializer(source, context=context).data, status=code)


# ---------------------------------------------------------------------
# /v1/knowledge-sources
# ---------------------------------------------------------------------
class KnowledgeSourceListView(GenericAPIView):
    authentication_classes = USER_OR_SECRET_KEY
    serializer_class = KnowledgeSourceSerializer
    pagination_class = PagePagination

    def get_permissions(self):
        needed = "knowledge.view" if self.request.method == "GET" else "knowledge.edit"
        return [(HasPermission.of(needed) | IsSecretKey)()]

    @extend_schema(
        parameters=[
            OpenApiParameter("status", str, enum=Status.values),
            OpenApiParameter("type", str, enum=Type.values),
            OpenApiParameter("search", str, description="Words in the name, address or file"),
        ],
        responses={200: KnowledgeSourceSerializer(many=True)},
    )
    def get(self, request):
        filters = SourceFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        # No tenant filter needed: Row-Level Security only returns this tenant's sources
        sources = KnowledgeSource.objects.select_related("created_by", "approved_by")
        sources = sources.order_by("-created_at", "-id")  # newest first
        for field in ("status", "type"):
            if filters.validated_data.get(field):
                sources = sources.filter(**{field: filters.validated_data[field]})
        search = filters.validated_data.get("search", "").strip()
        if search:  # decision 0038
            sources = sources.filter(
                Q(name__icontains=search)
                | Q(url__icontains=search)
                | Q(file_name__icontains=search)
            )
        page = self.paginate_queryset(sources)
        context = _context(page)
        return self.get_paginated_response(
            KnowledgeSourceSerializer(page, many=True, context=context).data
        )

    @extend_schema(request=CreateSourceSerializer, responses={201: KnowledgeSourceSerializer})
    def post(self, request):
        """Add a website or an uploaded document. It waits (pending) until approved."""
        serializer = CreateSourceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        source = KnowledgeSource(
            tenant=request.user.tenant,
            type=data["type"],
            name=data["name"],
            created_by=_created_by(request),
        )
        if source.type == Type.URL:
            source.url = data["url"]
        else:
            _use_upload(_check_upload(request, data["object_key"]), source)
        source.save()
        versions.record_added(source, versions.actor_of(request.user))
        record(
            request,
            "knowledge_source.created",
            target=("knowledge_source", source.id),
            metadata={"type": source.type},
        )
        return _ok(source, status.HTTP_201_CREATED)


class UploadUrlView(GenericAPIView):
    authentication_classes = USER_OR_SECRET_KEY
    permission_classes = [HasPermission.of("knowledge.edit") | IsSecretKey]
    serializer_class = UploadRequestSerializer

    @extend_schema(responses={200: UploadUrlSerializer})
    def post(self, request):
        """A link to upload one document straight to file storage (PUT, 15 minutes)."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        file_name = storage.safe_file_name(data["file_name"], data["content_type"])
        object_key = storage.upload_key(request.user.tenant_id, file_name)
        body = {
            "upload_url": storage.create_upload_url(
                object_key, data["content_type"], data["size_bytes"]
            ),
            "object_key": object_key,
            "expires_in": settings.KNOWLEDGE_UPLOAD_URL_SECONDS,
        }
        return Response(UploadUrlSerializer(body).data)


# ---------------------------------------------------------------------
# /v1/knowledge-sources/{id}
# ---------------------------------------------------------------------
class KnowledgeSourceDetailView(GenericAPIView):
    authentication_classes = USER_OR_SECRET_KEY
    serializer_class = KnowledgeSourceSerializer

    def get_permissions(self):
        if self.request.method == "GET":
            return [(HasPermission.of("knowledge.view") | IsSecretKey)()]
        return [HasPermission.of("knowledge.edit")()]  # change: people only

    def get(self, request, id):
        return _ok(_get_source(id))

    @extend_schema(
        request=UpdateSourceSerializer, responses={200: KnowledgeSourceSerializer}, auth=USER_ONLY
    )
    def patch(self, request, id):
        """Rename; a website's URL can only change while it waits for approval."""
        source = _get_source(id, for_update=True)
        serializer = UpdateSourceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if source.status in (Status.DELETING, Status.DELETED):
            raise Conflict("This source is deleted or being deleted.")
        if "url" in data:
            if source.type != Type.URL:
                raise DRFValidationError({"url": ["Only website sources have a URL."]})
            if source.status != Status.PENDING:
                raise Conflict(
                    "The URL can only change while the source waits for approval. "
                    "Add a new source instead."
                )
            source.url = data["url"]
        if "name" in data:
            source.name = data["name"]
        source.save()
        if "url" in data:
            versions.record_url(source)
        record(
            request,
            "knowledge_source.updated",
            target=("knowledge_source", source.id),
            metadata={"fields": sorted(data)},
        )
        return _ok(source)


class NewVersionView(GenericAPIView):
    authentication_classes = USER_OR_SECRET_KEY
    permission_classes = [HasPermission.of("knowledge.edit") | IsSecretKey]
    serializer_class = NewVersionSerializer

    @extend_schema(responses={200: KnowledgeSourceSerializer})
    def post(self, request, id):
        """A new document version, or crawl the website again. Needs approval again;
        the chatbot keeps answering from the previous version until the new one is ready."""
        source = _get_source(id, for_update=True)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        object_key = serializer.validated_data.get("object_key")

        if source.status not in KnowledgeSource.NEW_VERSION_FROM:
            raise Conflict(
                "A new version can only be started when the source is partially ready, ready, "
                "failed or rejected."
            )
        if source.type == Type.LEARNED_ANSWER:
            raise Conflict("Learned answers have no versions.")
        if source.type == Type.FILE and not object_key:
            raise DRFValidationError({"object_key": ["Upload the new file first."]})
        if source.type == Type.URL and object_key:
            raise DRFValidationError({"object_key": ["Website sources need an empty body."]})

        source_requests.ensure_none_waiting(source)
        upload = _check_upload(request, object_key) if object_key else None
        versions.ensure_current(source)  # the version being replaced keeps its record
        source.version = versions.next_number(source)  # after the highest ever (0027)
        source.status = Status.PENDING
        source.status_detail = None
        # The counters belong to the newest version: they start again (decision 0015).
        # active_version keeps the previous version until the new one is ready.
        for counter in KnowledgeSource.COUNTERS:
            setattr(source, counter, None)
        source.approved_by = None
        source.approved_at = None
        source.rejected_reason = None
        if upload is not None:
            _use_upload(upload, source)
        source.save()
        versions.record_added(source, versions.actor_of(request.user))
        record(
            request,
            "knowledge_source.new_version",
            target=("knowledge_source", source.id),
            metadata={"version": source.version},
        )
        return _ok(source)


class ApproveView(GenericAPIView):
    permission_classes = [HasPermission.of("knowledge.approve")]
    serializer_class = KnowledgeSourceSerializer

    @extend_schema(request=None, responses={200: KnowledgeSourceSerializer})
    def post(self, request, id):
        """Approve a waiting source: the ingestion job is queued."""
        source = _get_source(id, for_update=True)
        if source.status != Status.PENDING:
            raise Conflict("Only sources waiting for approval (pending) can be approved.")
        source.status = Status.APPROVED
        source.approved_by = request.user
        source.approved_at = timezone.now()
        source.save()
        versions.record_review(source, versions.actor_of(request.user), "approved")
        jobs.queue_ingestion(source)
        record(
            request,
            "knowledge_source.approved",
            target=("knowledge_source", source.id),
            metadata={"version": source.version},
        )
        return _ok(source)


class RejectView(GenericAPIView):
    permission_classes = [HasPermission.of("knowledge.approve")]
    serializer_class = RejectSerializer

    @extend_schema(responses={200: KnowledgeSourceSerializer})
    def post(self, request, id):
        source = _get_source(id, for_update=True)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if source.status != Status.PENDING:
            raise Conflict("Only sources waiting for approval (pending) can be rejected.")
        source.status = Status.REJECTED
        source.rejected_reason = serializer.validated_data["reason"]
        source.save()
        versions.record_review(
            source, versions.actor_of(request.user), "rejected", reason=source.rejected_reason
        )
        record(
            request,
            "knowledge_source.rejected",
            target=("knowledge_source", source.id),
            metadata={"version": source.version},
        )
        return _ok(source)


class SourcePreviewView(GenericAPIView):
    """ "Preview" in the dashboard: see what a source contains, in any status.

    - document: a short-lived link to the file; the dashboard shows it on screen, or offers a
      download for types a browser cannot show
    - website: its address
    - learned answer: its question and answer
    Every preview is written to the audit log: documents can contain personal data.
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [HasPermission.of("knowledge.view")]
    serializer_class = SourcePreviewSerializer

    @extend_schema(
        parameters=[
            OpenApiParameter("version", int, description="An older version (default: newest)")
        ],
        responses={200: SourcePreviewSerializer},
        auth=USER_ONLY,
    )
    def get(self, request, id):
        source = _get_source(id)
        if source.status in (Status.DELETING, Status.DELETED):
            raise Conflict("This source is deleted or being deleted.")
        what = _version_or_newest(source, request.query_params.get("version"))

        body = dict.fromkeys(SourcePreviewSerializer().fields, None)
        body["type"] = source.type
        if source.type == Type.FILE:
            body["file_url"] = storage.create_preview_url(
                what.object_key, what.file_name, what.content_type
            )
            body["file_name"] = what.file_name
            body["content_type"] = what.content_type
            body["size_bytes"] = what.size_bytes
            body["expires_at"] = timezone.now() + timedelta(
                seconds=settings.KNOWLEDGE_PREVIEW_URL_SECONDS
            )
        elif source.type == Type.URL:
            body["website_url"] = what.url
        else:
            content = what.content or {}
            body["question"] = content.get("question")
            body["answer"] = content.get("answer")

        record(
            request,
            "knowledge_source.previewed",
            target=("knowledge_source", source.id),
            metadata={"version": what.version},
        )
        return Response(SourcePreviewSerializer(body).data)


def _version_or_newest(source: KnowledgeSource, raw: str | None):
    """The record of ?version=N (404 if this source never had it), or the newest version."""
    if raw in (None, ""):
        return versions.ensure_current(source)
    try:
        number = int(raw)
    except ValueError:
        raise DRFValidationError({"version": ["A whole number."]}) from None
    found = KnowledgeSourceVersion.objects.filter(source=source, version=number).first()
    if found is None:
        raise NotFound("This source has no such version.")
    return found


# ---------------------------------------------------------------------
# /v1/knowledge-sources/{id}/versions
# ---------------------------------------------------------------------
class SourceVersionListView(GenericAPIView):
    """Every version of a source, newest first, with who added and reviewed it (and their
    role at that moment)."""

    authentication_classes = [JWTAuthentication]
    permission_classes = [HasPermission.of("knowledge.view")]
    serializer_class = SourceVersionSerializer
    pagination_class = PagePagination

    @extend_schema(responses={200: SourceVersionSerializer(many=True)}, auth=USER_ONLY)
    def get(self, request, id):
        source = _get_source(id)
        versions.ensure_current(source)
        highest = versions.highest_number(source)
        records = KnowledgeSourceVersion.objects.filter(source=source).order_by("-version")
        page = self.paginate_queryset(records)
        return self.get_paginated_response(
            SourceVersionSerializer(
                [version_body(item, source, highest) for item in page], many=True
            ).data
        )


# ---------------------------------------------------------------------
# /v1/knowledge-sources/{id}/requests (decision 0027)
# ---------------------------------------------------------------------
class SourceRequestView(GenericAPIView):
    """Ask for a change that an owner or admin must approve, with the reason:
    delete the source, or make an older version live again."""

    authentication_classes = [JWTAuthentication]
    permission_classes = [HasPermission.of("knowledge.edit")]
    serializer_class = CreateRequestSerializer

    @extend_schema(responses={201: KnowledgeSourceSerializer}, auth=USER_ONLY)
    def post(self, request, id):
        source = _get_source(id, for_update=True)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        item = source_requests.create(
            source,
            versions.actor_of(request.user),
            data["kind"],
            data["reason"],
            version=data.get("version"),
        )
        record(
            request,
            "knowledge_source.change_requested",
            target=("knowledge_source", source.id),
            metadata={"kind": item.kind, "version": item.version},
        )
        return _ok(source, status.HTTP_201_CREATED)


def _waiting_request(source: KnowledgeSource, request_id) -> KnowledgeSourceRequest:
    item = KnowledgeSourceRequest.objects.filter(source=source, id=request_id).first()
    if item is None:
        raise NotFound("This request does not exist.")
    if item.state != KnowledgeSourceRequest.State.PENDING:
        raise Conflict("This request was already decided.")
    return item


class ApproveRequestView(GenericAPIView):
    permission_classes = [HasPermission.of("knowledge.approve")]
    serializer_class = KnowledgeSourceSerializer

    @extend_schema(request=None, responses={200: KnowledgeSourceSerializer})
    def post(self, request, id, request_id):
        """Approve: delete the source, restore a deleted one (0034), or read the older version
        again and make it live."""
        source = _get_source(id, for_update=True)
        item = _waiting_request(source, request_id)
        source = source_requests.approve(item, versions.actor_of(request.user))
        action = {
            KnowledgeSourceRequest.Kind.DELETE: "knowledge_source.deleted",
            KnowledgeSourceRequest.Kind.UNDELETE: "knowledge_source.undeleted",
        }.get(item.kind, "knowledge_source.version_restored")
        record(
            request,
            action,
            target=("knowledge_source", source.id),
            metadata={"version": item.version, "request_id": str(item.id)},
        )
        return _ok(source)


class RejectRequestView(GenericAPIView):
    permission_classes = [HasPermission.of("knowledge.approve")]
    serializer_class = RejectSerializer

    @extend_schema(responses={200: KnowledgeSourceSerializer})
    def post(self, request, id, request_id):
        """Reject with a reason: nothing changes."""
        source = _get_source(id, for_update=True)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = _waiting_request(source, request_id)
        source_requests.reject(
            item, versions.actor_of(request.user), serializer.validated_data["reason"]
        )
        record(
            request,
            "knowledge_source.change_rejected",
            target=("knowledge_source", source.id),
            metadata={"kind": item.kind, "request_id": str(item.id)},
        )
        return _ok(source)
