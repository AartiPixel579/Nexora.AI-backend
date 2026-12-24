"""Requests that an owner or admin must approve first, with a reason (decision 0027):

- restore: make an older version live again. On approval the worker reads that version's own
  stored file (or website) again; the chatbot keeps the live version until it is ready.
  No new version number is made.
- delete: on approval the source is "deleting" (the chatbot stops using it at once); the
  worker removes the chunks but keeps the original, then it is "deleted", with who asked,
  why and who approved. It can be restored until removed_after (decision 0034).
- undelete: restore a deleted source within KNOWLEDGE_RESTORE_DAYS. On approval it becomes a
  new version, copied from the version that was live when it was deleted (else the newest):
  "approved" and read again if it was live, otherwise back to "pending" (it was never
  approved). Documents are read from their kept file; websites are read again from the site.

Names and roles are copied at that moment (like the version records).
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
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
    if kind == Kind.UNDELETE:
        _check_undelete(source)
    elif source.status in (Status.DELETING, Status.DELETED):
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


def _check_undelete(source: KnowledgeSource) -> KnowledgeSourceVersion:
    """A deleted source that can still be restored, and what it would bring back."""
    from knowledge.serializers import restorable_now

    if source.status == Status.DELETING:
        raise Conflict("This source is still being deleted. Try again in a minute.")
    if source.status != Status.DELETED:
        raise Conflict("Only deleted sources can be restored.")
    if not restorable_now(source):
        raise Conflict("This source can no longer be restored.")
    base = KnowledgeSourceVersion.objects.filter(
        source=source, version=source.restore_version
    ).first()
    if base is None:
        raise Conflict("This source can no longer be restored.")
    if source.type == Type.FILE and not storage.original_exists(base.object_key):
        raise Conflict("The file of this source is no longer stored.")
    return base


def delete(source: KnowledgeSource) -> None:
    """Approved delete: the chatbot stops using it now; the worker removes the chunks."""
    if source.status in (Status.DELETING, Status.DELETED):
        raise Conflict("This source is already deleted or being deleted.")
    now = timezone.now()
    source.restore_version = source.active_version or source.version
    source.was_live = source.active_version is not None
    source.status = Status.DELETING
    source.status_detail = None
    source.deleted_at = now
    source.removed_after = now + timedelta(days=settings.KNOWLEDGE_RESTORE_DAYS)
    source.restorable = False  # set by the worker's report, once the chunks are gone
    source.save()
    jobs.queue_deletion(source)


def undelete(
    source: KnowledgeSource, asked_by: versions.Actor, actor: versions.Actor
) -> KnowledgeSource:
    """Approved restore: a new version, copied from the one that was live (or the newest).
    The new version is recorded as added by who asked, and approved by who approved."""
    base = _check_undelete(source)
    source.version = versions.next_number(source)
    source.url = base.url
    source.file_name = base.file_name
    source.content_type = base.content_type
    source.size_bytes = base.size_bytes
    source.object_key = base.object_key
    source.content = base.content
    source.status_detail = None
    source.rejected_reason = None
    for counter in KnowledgeSource.COUNTERS:
        setattr(source, counter, None)
    source.deleted_at = None
    source.removed_after = None
    source.restorable = False
    source.restore_version = None
    if source.was_live:
        source.status = Status.APPROVED
        source.approved_by = actor.user
        source.approved_at = timezone.now()
    else:
        source.status = Status.PENDING
        source.approved_by = None
        source.approved_at = None
    source.was_live = False
    source.save()
    versions.record_added(source, asked_by, restored_from=base.version)
    if source.status == Status.APPROVED:
        versions.record_review(source, actor, KnowledgeSourceVersion.Review.APPROVED)
        jobs.queue_ingestion(source)  # the worker reads it again (a new version number)
    return source


def approve(item: KnowledgeSourceRequest, actor: versions.Actor) -> KnowledgeSource:
    source = item.source
    if item.kind == Kind.UNDELETE:
        asked_by = versions.Actor(item.requested_by, item.requested_by_name, item.requested_by_role)
        source = undelete(source, asked_by, actor)
    elif item.kind == Kind.RESTORE:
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
        delete(source)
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
