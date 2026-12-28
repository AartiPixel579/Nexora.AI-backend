"""What the bell shows (decision 0028), worked out from existing data, newest first.

- To do (owner, admin): sources waiting for approval, requests waiting (make an older version
  live, delete). Owner, admin and knowledge editor: learned answers to review. They stay until
  someone handles them, so they always count.
- News (everyone): what happened to the things YOU added or asked for in the last 30 days -
  your version approved / rejected / ready / failed, your request approved / rejected. They
  count until you mark them as read. A deleted source says until when it can be restored.
- Handed-over chats (decision 0035, while human_handoff is shown): a chat assigned to you,
  and chats waiting in the queue of a query type you answer. They count until resolved or
  taken.
- Removal soon (owner, admin, and whoever asked for the delete): a deleted source that will
  be removed for good within KNOWLEDGE_REMOVAL_REMINDER_DAYS (decision 0034). It counts
  until it is restored or removed.

All queries run in the user's tenant transaction (Row-Level Security).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone
from query_types import services as query_types
from roles import services as access

from accounts.models import User
from config import features
from knowledge.models import KnowledgeSource, KnowledgeSourceRequest, KnowledgeSourceVersion
from knowledge_candidates.models import KnowledgeCandidate
from notifications.models import NotificationState
from tickets.models import Ticket

NEWS_DAYS = 30
LIMIT = 20
REVIEWERS = (User.Role.OWNER, User.Role.ADMIN)
# Learned answers wait for an owner or admin (0013 update): the same people as REVIEWERS
CANDIDATE_REVIEWERS = REVIEWERS

Status = KnowledgeSource.Status


@dataclass
class Item:
    id: str
    kind: str
    text: str
    link: str
    at: datetime
    unread: bool


def read_at(user: User) -> datetime | None:
    state = NotificationState.objects.filter(user=user).first()
    return state.read_at if state else None


def mark_read(user: User) -> None:
    NotificationState.objects.update_or_create(
        user=user, defaults={"tenant_id": user.tenant_id, "read_at": timezone.now()}
    )


def summary(user: User) -> tuple[int, list[Item]]:
    """(how many to show on the bell, the newest items)."""
    todo = _todo(user)
    news = _news(user, read_at(user))
    items = sorted([*todo, *news], key=lambda item: item.at, reverse=True)
    count = len(todo) + sum(1 for item in news if item.unread)
    return count, items[:LIMIT]


# ---------------------------------------------------------------------
# To do
# ---------------------------------------------------------------------
def _todo(user: User) -> list[Item]:
    items: list[Item] = []
    if access.has(user, "knowledge.approve"):
        for source in KnowledgeSource.objects.filter(status=Status.PENDING):
            items.append(
                Item(
                    id=f"source-{source.id}-v{source.version}",
                    kind="source_waiting",
                    text=f'"{source.name}" (version {source.version}) is waiting for approval.',
                    link="/knowledge?status=pending",
                    at=source.updated_at,
                    unread=True,
                )
            )
        waiting = KnowledgeSourceRequest.objects.filter(
            state=KnowledgeSourceRequest.State.PENDING
        ).select_related("source")
        for item in waiting:
            asker = item.requested_by_name or "Someone"
            what = _what(item)
            items.append(
                Item(
                    id=f"request-{item.id}",
                    kind="request_waiting",
                    text=f'{asker} asked to {what} "{item.source.name}": "{item.reason}"',
                    link="/knowledge",
                    at=item.requested_at,
                    unread=True,
                )
            )
    items.extend(_removal_soon(user))
    if not features.hidden("human_handoff"):
        items.extend(_handoffs(user))
    if access.has(user, "learned_answers.approve") and not features.hidden("learned_answers"):
        for candidate in KnowledgeCandidate.objects.filter(
            status=KnowledgeCandidate.Status.PENDING
        ):
            question = (candidate.question or "").strip()
            short = f': "{question[:80]}"' if question else ""
            items.append(
                Item(
                    id=f"candidate-{candidate.id}",
                    kind="candidate_waiting",
                    text=f"A learned answer is waiting for review{short}",
                    link="/learned-answers",
                    at=candidate.created_at,
                    unread=True,
                )
            )
    return items


def _short(text: str | None) -> str:
    text = " ".join((text or "").split())
    return f': "{text[:80]}"' if text else ""


def _handoffs(user: User) -> list[Item]:
    """Chats handed over to you, and those waiting in your query types' queues (0035)."""
    items = []
    unresolved = Ticket.objects.exclude(status=Ticket.Status.RESOLVED).select_related("query_type")
    for ticket in unresolved.filter(assignee=user):
        items.append(
            Item(
                id=f"ticket-assigned-{ticket.id}",
                kind="ticket_assigned",
                text=f"A handed-over chat is assigned to you{_short(ticket.question)}",
                link=f"/handoff?ticket={ticket.id}",
                at=ticket.updated_at,
                unread=True,
            )
        )
    mine = query_types.types_of(user)
    for ticket in unresolved.filter(status=Ticket.Status.OPEN, query_type_id__in=mine):
        name = ticket.query_type.name if ticket.query_type else "General"
        items.append(
            Item(
                id=f"ticket-waiting-{ticket.id}",
                kind="ticket_waiting",
                text=f"{name}: a handed-over chat is waiting for someone{_short(ticket.question)}",
                link=f"/handoff?ticket={ticket.id}",
                at=ticket.created_at,
                unread=True,
            )
        )
    return items


def day(moment: datetime) -> str:
    """23 Jan 2027 (UTC)."""
    return moment.strftime("%-d %b %Y")


def _removal_soon(user: User) -> list[Item]:
    """Deleted sources removed for good within the next few days (decision 0034)."""
    now = timezone.now()
    soon = now + timedelta(days=settings.KNOWLEDGE_REMOVAL_REMINDER_DAYS)
    due = KnowledgeSource.objects.filter(
        status=Status.DELETED, restorable=True, removed_after__gt=now, removed_after__lte=soon
    )
    if not access.has(user, "knowledge.approve"):
        asked = KnowledgeSourceRequest.objects.filter(
            requested_by=user,
            kind=KnowledgeSourceRequest.Kind.DELETE,
            state=KnowledgeSourceRequest.State.APPROVED,
        ).values("source_id")
        due = due.filter(id__in=asked)
    return [
        Item(
            id=f"removal-{source.id}",
            kind="source_removal_soon",
            text=(
                f'"{source.name}" will be removed permanently on {day(source.removed_after)}. '
                "Restore it before then if you still need it."
            ),
            link="/knowledge?status=deleted",
            at=source.removed_after - timedelta(days=settings.KNOWLEDGE_REMOVAL_REMINDER_DAYS),
            unread=True,
        )
        for source in due
    ]


# ---------------------------------------------------------------------
# News about your own things
# ---------------------------------------------------------------------
def _news(user: User, seen: datetime | None) -> list[Item]:
    since = timezone.now() - timedelta(days=NEWS_DAYS)
    items: list[Item] = []

    def add(item_id, kind, text, at):
        items.append(
            Item(
                id=item_id,
                kind=kind,
                text=text,
                link="/knowledge",
                at=at,
                unread=seen is None or at > seen,
            )
        )

    mine = KnowledgeSourceVersion.objects.filter(added_by=user).select_related("source")
    # (Things you decided yourself are no news to you)
    for record in mine.filter(reviewed_at__gte=since).exclude(reviewed_by=user):
        name = record.source.name
        reviewer = _who(record.reviewed_by_name, record.reviewed_by_role)
        if record.review == KnowledgeSourceVersion.Review.APPROVED:
            add(
                f"approved-{record.id}",
                "version_approved",
                f'Your "{name}" (version {record.version}) was approved{reviewer}.',
                record.reviewed_at,
            )
        elif record.review == KnowledgeSourceVersion.Review.REJECTED:
            why = f': "{record.rejected_reason}"' if record.rejected_reason else ""
            add(
                f"rejected-{record.id}",
                "version_rejected",
                f'Your "{name}" (version {record.version}) was rejected{reviewer}{why}',
                record.reviewed_at,
            )
    # Ready or failed: the source's current version, if you added it
    for record in mine.filter(source__updated_at__gte=since):
        source = record.source
        if record.version != source.version:
            continue
        if source.status == Status.READY and source.last_ingested_at:
            add(
                f"ready-{record.id}",
                "version_ready",
                f'Your "{source.name}" (version {record.version}) is ready: '
                "the chatbot answers from it.",
                source.last_ingested_at,
            )
        elif source.status == Status.FAILED:
            why = f": {source.status_detail}" if source.status_detail else "."
            add(
                f"failed-{record.id}",
                "version_failed",
                f'Your "{source.name}" (version {record.version}) could not be read{why}',
                source.updated_at,
            )

    decided = (
        KnowledgeSourceRequest.objects.filter(requested_by=user, decided_at__gte=since)
        .exclude(decided_by=user)
        .select_related("source")
    )
    for item in decided:
        what = _what(item)
        decider = _who(item.decided_by_name, item.decided_by_role)
        if item.state == KnowledgeSourceRequest.State.APPROVED:
            add(
                f"request-approved-{item.id}",
                "request_approved",
                f'Your request to {what} "{item.source.name}" was approved{decider}.'
                + _restore_hint(item),
                item.decided_at,
            )
        else:
            why = f': "{item.decision_note}"' if item.decision_note else ""
            add(
                f"request-rejected-{item.id}",
                "request_rejected",
                f'Your request to {what} "{item.source.name}" was rejected{decider}{why}',
                item.decided_at,
            )
    return items


def _what(item: KnowledgeSourceRequest) -> str:
    if item.kind == KnowledgeSourceRequest.Kind.DELETE:
        return "delete"
    if item.kind == KnowledgeSourceRequest.Kind.UNDELETE:
        return "restore the deleted source"
    return f"make version {item.version} live again for"


def _restore_hint(item: KnowledgeSourceRequest) -> str:
    """For an approved delete: until when it can be restored (decision 0034)."""
    source = item.source
    if (
        item.kind != KnowledgeSourceRequest.Kind.DELETE
        or source.status not in (Status.DELETING, Status.DELETED)
        or source.removed_after is None
    ):
        return ""
    return (
        f" It can be restored until {day(source.removed_after)}; "
        "after that it is removed permanently."
    )


def _who(name: str | None, role: str | None) -> str:
    if not name:
        return ""
    label = User.Role(role).label if role in User.Role.values else None
    return f" by {name} ({label})" if label else f" by {name}"
