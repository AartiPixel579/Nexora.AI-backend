"""Request and response shapes of usage and analytics (B31), as in docs/openapi/core.yaml."""

import json
import re
from datetime import timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from rest_framework import serializers

from usage.models import UsageEvent
from usage.plans import METRICS

Type = UsageEvent.Type
MAX_METADATA_BYTES = 4096
# Counted once per event: the value must be 1
SINGLE = {Type.MESSAGE, Type.UNANSWERED_QUESTION, Type.ESCALATION}
# Whole numbers
WHOLE = {Type.LLM_TOKENS}


# ---------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------
class UsageEventInSerializer(serializers.Serializer):
    type = serializers.ChoiceField(choices=Type.values)
    value = serializers.FloatField(min_value=0)
    occurred_at = serializers.DateTimeField()
    conversation_id = serializers.UUIDField(required=False, allow_null=True)
    metadata = serializers.DictField(required=False, default=dict)

    def validate_metadata(self, value):
        if len(json.dumps(value, default=str).encode()) > MAX_METADATA_BYTES:
            raise serializers.ValidationError(f"Keep metadata under {MAX_METADATA_BYTES} bytes.")
        return value

    def validate(self, attrs):
        kind, value = attrs["type"], attrs["value"]
        if kind in SINGLE and value != 1:
            raise serializers.ValidationError({"value": [f"Must be 1 for {kind}."]})
        if kind in WHOLE and value != int(value):
            raise serializers.ValidationError({"value": [f"Must be a whole number for {kind}."]})
        return attrs


class UsageEventsRequestSerializer(serializers.Serializer):
    events = UsageEventInSerializer(many=True, min_length=1, max_length=100)


class PeriodFilterSerializer(serializers.Serializer):
    # The query parameter is "from", a Python keyword: the view passes it as from_
    from_ = serializers.DateTimeField(required=False)
    to = serializers.DateTimeField(required=False)

    def validate(self, attrs):
        if "from_" in attrs and "to" in attrs and attrs["from_"] >= attrs["to"]:
            raise serializers.ValidationError({"from": ["Must be before 'to'."]})
        return attrs


OFFSET = re.compile(r"^([+-])(\d{2}):(\d{2})$")


def zone_of(value: str) -> tzinfo | None:
    """A UTC offset like "+05:30" (what the dashboard sends: it needs no time zone data on the
    server), or an IANA name like "Asia/Kolkata" when the server has the data. None if neither.
    """
    found = OFFSET.match(value)
    if found:
        sign, hours, minutes = found.groups()
        if int(hours) > 14 or int(minutes) >= 60:
            return None
        delta = timedelta(hours=int(hours), minutes=int(minutes))
        return timezone(-delta if sign == "-" else delta)
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        return None


class DailyFilterSerializer(PeriodFilterSerializer):
    """GET /v1/analytics/daily (decision 0038): the days are counted in this time zone."""

    tz = serializers.CharField(max_length=64, required=False, default="UTC")

    def validate_tz(self, value):
        if zone_of(value) is None:
            raise serializers.ValidationError('Unknown time zone. Send a UTC offset like "+05:30".')
        return value


class QuotaQuerySerializer(serializers.Serializer):
    metric = serializers.ChoiceField(choices=list(METRICS))


# ---------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------
class EventsAcceptedSerializer(serializers.Serializer):
    accepted = serializers.IntegerField(min_value=0)


class QuotaSerializer(serializers.Serializer):
    metric = serializers.CharField()
    limit = serializers.IntegerField(allow_null=True)
    used = serializers.IntegerField(min_value=0)
    remaining = serializers.IntegerField(allow_null=True)
    period_start = serializers.DateTimeField()
    period_end = serializers.DateTimeField()
    allowed = serializers.BooleanField()


class AnalyticsSummarySerializer(serializers.Serializer):
    messages = serializers.IntegerField()
    conversations = serializers.IntegerField()
    llm_tokens = serializers.IntegerField()
    avg_response_time_ms = serializers.FloatField(allow_null=True)
    unanswered_questions = serializers.IntegerField()
    escalations = serializers.IntegerField()
    # Visitor messages answered ÷ asked, 0..1; null without messages (decision 0038)
    answer_rate = serializers.FloatField(allow_null=True, min_value=0, max_value=1)


class DayCountSerializer(serializers.Serializer):
    date = serializers.DateField()
    conversations = serializers.IntegerField(min_value=0)
    messages = serializers.IntegerField(min_value=0)
    unanswered_questions = serializers.IntegerField(min_value=0)


class AnalyticsDailySerializer(serializers.Serializer):
    timezone = serializers.CharField()
    items = DayCountSerializer(many=True)


class LearnedAnswerRefSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    status = serializers.CharField()


class UnansweredQuestionSerializer(serializers.Serializer):
    question = serializers.CharField()
    count = serializers.IntegerField(min_value=1)
    last_asked_at = serializers.DateTimeField()
    # The newest learned answer to this question, if any (decision 0037)
    learned_answer = LearnedAnswerRefSerializer(allow_null=True)


class UsageMetricSerializer(serializers.Serializer):
    metric = serializers.CharField()
    limit = serializers.IntegerField(allow_null=True)
    used = serializers.IntegerField(min_value=0)
    remaining = serializers.IntegerField(allow_null=True)


class UsageSerializer(serializers.Serializer):
    plan = serializers.CharField()
    period_start = serializers.DateTimeField()
    period_end = serializers.DateTimeField()
    metrics = UsageMetricSerializer(many=True)
