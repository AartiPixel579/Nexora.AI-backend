"""Version records of knowledge sources: who added and reviewed each version, and when.

Every change that creates or reviews a version calls one of these. Names and roles are copied
at that moment (see KnowledgeSourceVersion). Sources from before this table get the record of
their current version the first time they are touched (ensure_current): the tenants table is
protected by Row-Level Security, so a migration could not fill them in for every company.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils import timezone

from accounts.models import User
from knowledge.models import KnowledgeSource, KnowledgeSourceVersion

API_KEY_NAME = "API key"
SYSTEM_NAME = "System"


@dataclass(frozen=True)
class Actor:
    """Who did something, as they were at that moment."""

    user: User | None
    name: str
    role: str | None


def actor_of(user) -> Actor:
    """A dashboard user (name + role now), or a company's API key (no person)."""
    if isinstance(user, User):
        return Actor(user, user.name, user.role)
    return Actor(None, API_KEY_NAME, None)


SYSTEM = Actor(None, SYSTEM_NAME, None)


def _what(source: KnowledgeSource) -> dict:
    return {
        "url": source.url,
        "file_name": source.file_name,
        "content_type": source.content_type,
        "size_bytes": source.size_bytes,
        "object_key": source.object_key,
        "content": source.content,
    }


def record_added(
    source: KnowledgeSource, actor: Actor, *, restored_from: int | None = None
) -> KnowledgeSourceVersion:
    """The record of the source's newest version (call after source.save())."""
    return KnowledgeSourceVersion.objects.create(
        tenant_id=source.tenant_id,
        source=source,
        version=source.version,
        restored_from=restored_from,
        added_by=actor.user,
        added_by_name=actor.name,
        added_by_role=actor.role,
        added_at=timezone.now(),
        **_what(source),
    )


def record_review(
    source: KnowledgeSource,
    actor: Actor,
    review: str,
    *,
    reason: str | None = None,
) -> KnowledgeSourceVersion:
    """Approved or rejected: the reviewer of the source's newest version."""
    record = ensure_current(source)
    record.review = review
    record.reviewed_by = actor.user
    record.reviewed_by_name = actor.name
    record.reviewed_by_role = actor.role
    record.reviewed_at = source.approved_at if review == "approved" else timezone.now()
    record.rejected_reason = reason
    record.save()
    return record


def record_url(source: KnowledgeSource) -> None:
    """A waiting website's address was changed: its version record follows."""
    KnowledgeSourceVersion.objects.filter(source=source, version=source.version).update(
        url=source.url
    )


def ensure_current(source: KnowledgeSource) -> KnowledgeSourceVersion:
    """The record of the source's newest version; created from the source if it is missing
    (sources from before this table: roles were not recorded then, so they stay empty)."""
    record = KnowledgeSourceVersion.objects.filter(source=source, version=source.version).first()
    if record is not None:
        return record
    first = source.version == 1
    creator = source.created_by if first else None
    reviewer = source.approved_by
    review = None
    if reviewer is not None or source.approved_at is not None:
        review = KnowledgeSourceVersion.Review.APPROVED
    elif source.status == KnowledgeSource.Status.REJECTED:
        review = KnowledgeSourceVersion.Review.REJECTED
    return KnowledgeSourceVersion.objects.create(
        tenant_id=source.tenant_id,
        source=source,
        version=source.version,
        added_by=creator,
        added_by_name=creator.name if creator else None,
        added_at=source.created_at if first else source.updated_at,
        review=review,
        reviewed_by=reviewer,
        reviewed_by_name=reviewer.name if reviewer else None,
        reviewed_at=source.approved_at,
        rejected_reason=source.rejected_reason if review == "rejected" else None,
        **_what(source),
    )


def current_records(sources) -> dict:
    """{source id: record of its newest version} for a page of sources, in one query.
    Sources without a record yet are simply missing (the dashboard shows the old fields)."""
    wanted = {(source.id, source.version) for source in sources}
    if not wanted:
        return {}
    records = KnowledgeSourceVersion.objects.filter(
        source_id__in={source_id for source_id, _ in wanted}
    )
    return {
        record.source_id: record
        for record in records
        if (record.source_id, record.version) in wanted
    }


def next_number(source: KnowledgeSource) -> int:
    """The number for a new version: after the highest one ever made (an older version may be
    the source's current one again after "make live", decision 0027)."""
    highest = (
        KnowledgeSourceVersion.objects.filter(source=source)
        .order_by("-version")
        .values_list("version", flat=True)
        .first()
    )
    return max(source.version, highest or 0) + 1


def highest_number(source: KnowledgeSource) -> int:
    return next_number(source) - 1
