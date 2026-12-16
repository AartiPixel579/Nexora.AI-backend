"""Plans, periods and limits (B31; decision 0021).

- Limits per plan come from settings.USAGE_PLANS (the manager changes them there); None =
  unlimited. Only `messages` is limited for now; `llm_tokens` is counted, never blocked.
- The period is the calendar month in UTC: it starts on the 1st at 00:00 UTC and ends
  (exclusive) at the next 1st.
- A company's FIRST month is shorter, so its limit is reduced to the days left, rounded up:
  joining on 20 December (12 of 31 days) gives ceil(500 * 12 / 31) = 194 messages.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime

from django.conf import settings

logger = logging.getLogger(__name__)

METRICS = ("messages", "llm_tokens")  # shown in /v1/usage, in this order
LIMITED = ("messages",)  # may block; the others are only counted
DEFAULT_PLAN = "free"


@dataclass(frozen=True)
class Period:
    start: datetime  # first day of the month, 00:00 UTC
    end: datetime  # first day of the next month, 00:00 UTC (exclusive)

    @property
    def days(self) -> int:
        return (self.end - self.start).days


def month_of(moment: datetime) -> Period:
    moment = moment.astimezone(UTC)
    start = datetime(moment.year, moment.month, 1, tzinfo=UTC)
    end = datetime(moment.year + (moment.month == 12), moment.month % 12 + 1, 1, tzinfo=UTC)
    return Period(start, end)


def plan_limits(plan: str) -> dict[str, int | None]:
    plans = settings.USAGE_PLANS
    if plan not in plans:
        logger.warning("Unknown plan %r: using the %s limits", plan, DEFAULT_PLAN)
        plan = DEFAULT_PLAN
    return plans[plan]


def limit_for(tenant, metric: str, period: Period) -> int | None:
    """The tenant's limit for one metric in one period (None = unlimited)."""
    if metric not in LIMITED:
        return None
    base = plan_limits(tenant.plan).get(metric)
    if base is None:
        return None
    joined: date = tenant.created_at.astimezone(UTC).date()
    if period.start.date() <= joined < period.end.date():
        days_left = (period.end.date() - joined).days
        return math.ceil(base * days_left / period.days)
    return base
