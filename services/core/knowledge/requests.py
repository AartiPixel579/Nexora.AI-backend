"""Requests that an owner or admin must approve first, with a reason (decision 0027):

- restore: make an older version live again. On approval the worker reads that version's own
  stored file (or website) again; the chatbot keeps the live version until it is ready.
  No new version number is made.
- delete: on approval the worker removes the chunks and files; the source stays in the list
  as "deleted", with who asked, why, and who approved.

Names and roles are copied at that moment (like the version records).
"""

from __future__ import annotations

from django.utils import timezone

from knowledge import jobs, storage, versions
from knowledge.models import KnowledgeSource, KnowledgeSourceRequest, KnowledgeSourceVersion
from platform_common.errors import Conflict

Kind = KnowledgeSourceRequest.Kind
State = KnowledgeSourceRequest.State
Status = KnowledgeSource.Status
Type = KnowledgeSource.Type


def waiting(source: KnowledgeSource) -> KnowledgeSourceRequest | None:
    return KnowledgeSourceRequest.objects.filter(source=source, state=State.PENDING).first()


def ensure_none_waiting(source: KnowledgeSource) -> None:
    if waiting(source) is not None:
        raise Conflict("A request for this source is waiting for approval. Decide it first.")


def latest(sources) -> dict:
    """{source id: its most recent request} for a page of sources, in one query."""
    ids = [source.id for source in sources]
    found: dict = {}
    if not ids:
        return found
    for item in KnowledgeSourceRequest.objects.filter(source_id__in=ids).order_by(
        "source_id", "-requested_at"
    ):
        found.setdefault(item.source_id, item)
    return found


def create(source: KnowledgeSource, actor: versions.Actor, kind: str, reason: str, version=None):
    if source.status in (Status.DELETING, Status.DELETED):
        raise Conflict("This source is deleted or being deleted.")
    ensure_none_waiting(source)
    if kind == Kind.RESTORE:
        _check_restore(source, version)
    return KnowledgeSourceRequest.objects.create(
        tenant_id=source.tenant_id,
        source=source,
        kind=kind,
        version=version if kind == Kind.RESTORE else None,
        reason=reason,
        requested_by=actor.user,
        requested_by_name=actor.name,
        requested_by_role=actor.role,
        requested_at=timezone.now(),
    )


def _check_restore(source: KnowledgeSource, version: int | None) -> KnowledgeSourceVersion:
    if source.type == Type.LEARNED_ANSWER:
        raise Conflict("Learned answers have no versions.")
    if source.status not in KnowledgeSource.NEW_VERSION_FROM:
        raise Conflict(
            "An older version can only be made live when the source is partially ready, "
            "ready, failed or rejected."
        )
    versions.ensure_current(source)
    old = KnowledgeSourceVersion.objects.filter(source=source, version=version).first()
    if old is None:
        from rest_framework.exceptions import NotFound

        raise NotFound("This source has no such version.")
    if version == source.active_version:
        raise Conflict("This version is already live.")
    if source.type == Type.FILE and not storage.original_exists(old.object_key):
        raise Conflict("The file of that version is no longer stored.")
    return old


def approve(item: KnowledgeSourceRequest, actor: versions.Actor) -> KnowledgeSource:
    source = item.source
    if item.kind == Kind.RESTORE:
        old = _check_restore(source, item.version)
        # The source points at that version again: same number, its own file or address
        source.version = old.version
        source.url = old.url
        source.file_name = old.file_name
        source.content_type = old.content_type
        source.size_bytes = old.size_bytes
        source.object_key = old.object_key
        source.status = Status.APPROVED
        source.status_detail = None
        for counter in KnowledgeSource.COUNTERS:
            setattr(source, counter, None)
        source.approved_by = actor.user
        source.approved_at = timezone.now()
        source.rejected_reason = None
        source.save()
        jobs.queue_ingestion(source)  # live once it is ready; the current one answers until then
    else:
        if source.status in (Status.DELETING, Status.DELETED):
            raise Conflict("This source is already deleted or being deleted.")
        source.status = Status.DELETING
        source.status_detail = None
        source.save()
        jobs.queue_deletion(source)
    _decide(item, actor, State.APPROVED)
    return source


def reject(item: KnowledgeSourceRequest, actor: versions.Actor, reason: str) -> None:
    _decide(item, actor, State.REJECTED, note=reason)


def _decide(item, actor: versions.Actor, state: str, note: str | None = None) -> None:
    item.state = state
    item.decided_by = actor.user
    item.decided_by_name = actor.name
    item.decided_by_role = actor.role
    item.decided_at = timezone.now()
    item.decision_note = note
    item.save()
