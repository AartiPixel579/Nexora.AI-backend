"""Usage, quotas and analytics (B31; decision 0021), as in docs/openapi/core.yaml.

    POST /internal/v1/usage-events          any service with a tenant: up to 100 events
    GET  /internal/v1/quota?metric=messages chat/voice before answering: allowed or not
    GET  /v1/analytics/summary              owner, admin, viewer: totals for a period
    GET  /v1/analytics/unanswered-questions owner, admin, viewer: most frequent first
    GET  /v1/usage                          owner, admin, viewer: plan, limits, usage

Row-Level Security: everything only ever sees or writes the caller's own tenant.
Without from/to the analytics cover the current calendar month (UTC).
"""

from django.db.models import Avg, Count, Max, Q, Sum
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from accounts.models import User
from accounts.permissions import HasPermission
from audit.views import IsServiceWithTenant
from config.features import hidden
from platform_common.pagination import PagePagination
from platform_common.tenancy.service_token import ServiceTokenAuthentication
from tenants.models import Tenant
from usage import record
from usage.models import UsageEvent
from usage.plans import METRICS, limit_for, month_of
from usage.serializers import (
    AnalyticsSummarySerializer,
    EventsAcceptedSerializer,
    PeriodFilterSerializer,
    QuotaQuerySerializer,
    QuotaSerializer,
    UnansweredQuestionSerializer,
    UsageEventsRequestSerializer,
    UsageSerializer,
)

Type = UsageEvent.Type
Role = User.Role
READERS = (Role.OWNER, Role.ADMIN, Role.VIEWER)
PERIOD_PARAMETERS = [
    OpenApiParameter("from", str, description="date-time"),
    OpenApiParameter("to", str, description="date-time"),
]


def metric_state(tenant, metric: str, period) -> dict:
    limit = limit_for(tenant, metric, period)
    used = record.used(tenant.id, metric, period.start)
    return {
        "metric": metric,
        "limit": limit,
        "used": used,
        "remaining": None if limit is None else max(limit - used, 0),
    }


def period_filter(request):
    """The events between from and to (default: the current calendar month)."""
    query = request.query_params
    filters = PeriodFilterSerializer(
        data={key: query[name] for key, name in (("from_", "from"), ("to", "to")) if name in query}
    )
    filters.is_valid(raise_exception=True)
    wanted = filters.validated_data
    start = wanted.get("from_", month_of(timezone.now()).start)
    events = UsageEvent.objects.filter(occurred_at__gte=start)
    if "to" in wanted:
        events = events.filter(occurred_at__lt=wanted["to"])
    return events


# ---------------------------------------------------------------------
# Internal: other services
# ---------------------------------------------------------------------
class InternalUsageEventsView(GenericAPIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsServiceWithTenant]
    serializer_class = UsageEventsRequestSerializer

    @extend_schema(operation_id="internal_usage_events", responses={202: EventsAcceptedSerializer})
    def post(self, request):
        serializer = UsageEventsRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        caller = request.user
        accepted = record.store_events(
            caller.tenant_id, caller.service, serializer.validated_data["events"]
        )
        return Response({"accepted": accepted}, status=status.HTTP_202_ACCEPTED)


class InternalQuotaView(GenericAPIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsServiceWithTenant]
    serializer_class = QuotaSerializer

    @extend_schema(
        operation_id="internal_quota_get",
        parameters=[OpenApiParameter("metric", str, required=True)],
        responses={200: QuotaSerializer},
    )
    def get(self, request):
        query = QuotaQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        tenant = Tenant.objects.get(id=request.user.tenant_id)  # RLS: only its own row
        period = month_of(timezone.now())
        state = metric_state(tenant, query.validated_data["metric"], period)
        allowed = state["limit"] is None or state["used"] < state["limit"]
        return Response(
            {**state, "period_start": period.start, "period_end": period.end, "allowed": allowed}
        )


# ---------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------
class AnalyticsSummaryView(GenericAPIView):
    permission_classes = [HasPermission.of("analytics.view")]
    serializer_class = AnalyticsSummarySerializer

    @extend_schema(
        operation_id="analytics_summary",
        parameters=PERIOD_PARAMETERS,
        responses={200: AnalyticsSummarySerializer},
    )
    def get(self, request):
        totals = period_filter(request).aggregate(
            messages=Sum("value", filter=Q(type=Type.MESSAGE)),
            conversations=Count("conversation_id", filter=Q(type=Type.MESSAGE), distinct=True),
            llm_tokens=Sum("value", filter=Q(type=Type.LLM_TOKENS)),
            avg_response_time_ms=Avg("value", filter=Q(type=Type.RESPONSE_TIME_MS)),
            unanswered_questions=Count("id", filter=Q(type=Type.UNANSWERED_QUESTION)),
            escalations=Count("id", filter=Q(type=Type.ESCALATION)),
        )
        avg = totals["avg_response_time_ms"]
        return Response(
            {
                "messages": int(totals["messages"] or 0),
                "conversations": totals["conversations"],
                "llm_tokens": int(totals["llm_tokens"] or 0),
                "avg_response_time_ms": None if avg is None else round(avg, 1),
                "unanswered_questions": totals["unanswered_questions"],
                "escalations": totals["escalations"],
            }
        )


# Knowledge editors also see unanswered questions, to write answers (decision 0037)
UNANSWERED_READERS = (*READERS, Role.KNOWLEDGE_EDITOR)


def _learned_answers(keys: list[str]) -> dict[str, dict]:
    """The newest learned answer for each question key (0037); hidden learned answers: none."""
    from knowledge_candidates.models import KnowledgeCandidate

    newest: dict[str, dict] = {}
    rows = (
        KnowledgeCandidate.objects.filter(question_key__in=keys)
        .order_by("question_key", "-created_at", "-id")
        .values("question_key", "id", "status")
    )
    for row in rows:
        newest.setdefault(row["question_key"], {"id": row["id"], "status": row["status"]})
    return newest


class UnansweredQuestionsView(GenericAPIView):
    permission_classes = [HasPermission.of("analytics.view", "learned_answers.review")]
    serializer_class = UnansweredQuestionSerializer
    pagination_class = PagePagination

    @extend_schema(
        operation_id="analytics_unanswered_questions",
        parameters=PERIOD_PARAMETERS,
        responses={200: UnansweredQuestionSerializer(many=True)},
    )
    def get(self, request):
        groups = (
            period_filter(request)
            .filter(type=Type.UNANSWERED_QUESTION, question_key__isnull=False)
            .values("question_key")
            .annotate(question=Max("question"), count=Count("id"), last_asked_at=Max("occurred_at"))
            .order_by("-count", "-last_asked_at", "question_key")
        )
        page = self.paginate_queryset(groups)
        answers = {}
        if not hidden("learned_answers"):
            answers = _learned_answers([group["question_key"] for group in page])
        for group in page:
            group["learned_answer"] = answers.get(group["question_key"])
        return self.get_paginated_response(UnansweredQuestionSerializer(page, many=True).data)


class UsageView(GenericAPIView):
    permission_classes = [HasPermission.of("analytics.view")]
    serializer_class = UsageSerializer

    @extend_schema(operation_id="usage_get", responses={200: UsageSerializer})
    def get(self, request):
        tenant = request.user.tenant
        period = month_of(timezone.now())
        return Response(
            {
                "plan": tenant.plan,
                "period_start": period.start,
                "period_end": period.end,
                "metrics": [metric_state(tenant, metric, period) for metric in METRICS],
            }
        )
