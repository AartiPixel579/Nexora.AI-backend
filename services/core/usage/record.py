"""Storing usage events and raising the counters (B31; decision 0021).

Every event is stored for analytics. Messages and AI tokens also raise the tenant's counter
for the event's calendar month, in the same transaction (an atomic "add n" in Postgres, so
two calls at the same moment cannot lose a count).

Known limitation (decision 0021): events have no ID, so if a service sends the same call
twice (a retry after a network error), its events are counted twice.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime

from django.db import connection
from django.utils import timezone

from audit.privacy import safe_metadata
from platform_common.privacy import protect
from usage.models import UsageEvent
from usage.plans import month_of

Type = UsageEvent.Type

# Which event types raise which counter
COUNTED = {Type.MESSAGE: "messages", Type.LLM_TOKENS: "llm_tokens"}
QUESTION_KEY_LENGTH = 500


def question_key(question: str) -> str:
    """Equal questions group together: case and extra spaces do not matter."""
    return re.sub(r"\s+", " ", question).strip().casefold()[:QUESTION_KEY_LENGTH]


def store_events(tenant_id, source: str, items: list[dict]) -> int:
    """Store validated events for the current tenant; returns how many were stored."""
    now = timezone.now()
    events, raises = [], defaultdict(int)
    for item in items:
        kind = item["type"]
        occurred_at = min(item["occurred_at"], now)  # a clock far ahead counts as now
        question = None
        metadata = safe_metadata(item.get("metadata") or {})
        if kind == Type.UNANSWERED_QUESTION:
            # Already masked by the sender; scanned again here as a safety net (B17)
            question = protect(str(metadata.pop("question", "") or "")).text.strip() or None
        events.append(
            UsageEvent(
                tenant_id=tenant_id,
                type=kind,
                value=item["value"],
                occurred_at=occurred_at,
                conversation_id=item.get("conversation_id"),
                question=question,
                question_key=question_key(question) if question else None,
                metadata=metadata,
                source=source,
            )
        )
        if kind in COUNTED:
            raises[(COUNTED[kind], month_of(occurred_at).start.date())] += int(item["value"])
    UsageEvent.objects.bulk_create(events)
    for (metric, period_start), amount in raises.items():
        _raise_counter(tenant_id, metric, period_start, amount)
    return len(events)


def _raise_counter(tenant_id, metric: str, period_start, amount: int) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO usage_counters (tenant_id, metric, period_start, used)"
            " VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (tenant_id, metric, period_start)"
            " DO UPDATE SET used = usage_counters.used + EXCLUDED.used",
            [str(tenant_id), metric, period_start, amount],
        )


def used(tenant_id, metric: str, period_start: datetime) -> int:
    from usage.models import UsageCounter

    row = (
        UsageCounter.objects.filter(
            tenant_id=tenant_id, metric=metric, period_start=period_start.date()
        )
        .values_list("used", flat=True)
        .first()
    )
    return row or 0
