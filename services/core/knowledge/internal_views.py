"""Internal endpoints for the ingestion worker (B13 <-> B14), docs/openapi/core.yaml.

GET    /internal/v1/knowledge-sources/{id}         everything needed to ingest a source
PATCH  /internal/v1/knowledge-sources/{id}/status  the worker reports progress
DELETE /internal/v1/knowledge-sources/{id}         the chunks are gone: "deleted" (restorable)
POST   /internal/v1/knowledge-sources/{id}/purged  the files are gone too: remove the row (0034)

Only the ingestion worker may call these, with a service token (X-Service-Token,
platform-common B04) that carries the tenant. The tenant from the token becomes the
current tenant, so Row-Level Security applies here too. User logins are not accepted.
"""

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from audit.models import AuditEvent
from knowledge.models import KnowledgeSource
from knowledge.serializers import (
    InternalKnowledgeSourceSerializer,
    KnowledgeSourceSerializer,
    StatusUpdateSerializer,
    check_pages_within_total,
)
from knowledge.views import _get_source
from platform_common.errors import Conflict
from platform_common.tenancy.service_token import ServiceIdentity, ServiceTokenAuthentication

Status = KnowledgeSource.Status

INGESTION_WORKER = "ingestion-worker"
FAILED_DEFAULT = "The source could not be read."


class IsIngestionWorker(BasePermission):
    """A valid service token from the ingestion worker, for one tenant."""

    message = "Only the ingestion worker may call this endpoint."

    def has_permission(self, request, view) -> bool:
        caller = request.user
        return (
            isinstance(caller, ServiceIdentity)
            and caller.service == INGESTION_WORKER
            and caller.tenant_id is not None
        )


class InternalView(GenericAPIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsIngestionWorker]


class InternalSourceView(InternalView):
    serializer_class = InternalKnowledgeSourceSerializer

    def get(self, request, id):
        source = _get_source(id)
        return Response(InternalKnowledgeSourceSerializer(source).data)

    @extend_schema(responses={204: None})
    def delete(self, request, id):
        source = _get_source(id, for_update=True)
        if source.status != Status.DELETING:
            raise Conflict("Only sources being deleted can be removed.")
        # The chunks are gone, the original is kept: the row stays as "deleted" (who asked,
        # why and who approved, decision 0027) and can be restored until removed_after (0034)
        source.status = Status.DELETED
        source.status_detail = None
        source.active_version = None
        for counter in KnowledgeSource.COUNTERS:
            setattr(source, counter, None)
        source.restorable = True
        source.save()
        return Response(status=status.HTTP_204_NO_CONTENT)


class InternalPurgedView(InternalView):
    """The worker removed every file of a source whose restore time is over: remove the row,
    with its versions and requests (decision 0034). The audit log keeps the history."""

    @extend_schema(request=None, responses={204: None})
    def post(self, request, id):
        source = _get_source(id, for_update=True)
        if source.status != Status.DELETED or (
            source.removed_after is None or source.removed_after > timezone.now()
        ):
            raise Conflict("Only deleted sources whose restore time is over can be removed.")
        AuditEvent.objects.create(
            tenant_id=source.tenant_id,
            action="knowledge_source.removed",
            actor_type=AuditEvent.ActorType.SYSTEM,
            actor_id=INGESTION_WORKER,
            target_type="knowledge_source",
            target_id=str(source.id),
            occurred_at=timezone.now(),
            source="core-service",
            metadata={"name": source.name, "type": source.type, "deleted_at": _iso(source)},
        )
        source.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _iso(source) -> str | None:
    return source.deleted_at.isoformat() if source.deleted_at else None


class InternalStatusView(InternalView):
    serializer_class = StatusUpdateSerializer

    @extend_schema(responses={200: KnowledgeSourceSerializer})
    def patch(self, request, id):
        source = _get_source(id, for_update=True)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        new_status = data["status"]

        # An outdated job (older version, deleted source) or a source that was never
        # approved: refuse, the worker then stops (contract: 409 is ignored by it)
        if data["version"] != source.version:
            raise Conflict("This update is about an older version.")
        # A late update that would move the source backwards (decision 0015): 200, unchanged
        if source.status in KnowledgeSource.IGNORED_WORKER_STATUS[new_status]:
            return Response(KnowledgeSourceSerializer(source).data)
        if source.status not in KnowledgeSource.ALLOWED_WORKER_STATUS[new_status]:
            raise Conflict(f"A source in status {source.status} cannot become {new_status}.")

        keep_highest_counters(source, data)
        source.status = new_status
        if new_status == Status.INGESTING:
            source.status_detail = None
        elif new_status == Status.PARTIALLY_READY:
            if "status_detail" in data:  # e.g. the pages that could not be read
                source.status_detail = data["status_detail"] or None
            if source.active_version is None:
                # A first upload: the chatbot answers from the pages that are ready. A new
                # version of an active source takes over only when it is ready.
                source.active_version = source.version
        elif new_status == Status.READY:
            source.status_detail = data.get("status_detail") or None
            source.active_version = source.version  # the chatbot now answers from it
            source.last_ingested_at = timezone.now()
        else:  # failed: the previous version (if any) stays active
            source.status_detail = data.get("status_detail") or FAILED_DEFAULT
        source.save()
        return Response(KnowledgeSourceSerializer(source).data)


def keep_highest_counters(source: KnowledgeSource, data: dict) -> None:
    """Counters only grow within a version: updates can arrive late or twice (0015)."""
    for name in KnowledgeSource.COUNTERS:
        new = data.get(name)
        if new is not None:
            old = getattr(source, name)
            setattr(source, name, new if old is None else max(old, new))
    check_pages_within_total(source.pages_total, source.pages_ready, source.pages_failed)
