"""Routes of usage and analytics (B31). Paths as in docs/openapi/core.yaml (no trailing slash)."""

from django.urls import path

from usage import views

# Mounted at /v1/ (config/urls.py)
urlpatterns = [
    path("analytics/summary", views.AnalyticsSummaryView.as_view(), name="analytics-summary"),
    path("analytics/daily", views.AnalyticsDailyView.as_view(), name="analytics-daily"),
    path(
        "analytics/unanswered-questions",
        views.UnansweredQuestionsView.as_view(),
        name="analytics-unanswered-questions",
    ),
    path("usage", views.UsageView.as_view(), name="usage"),
]

# Mounted at /internal/v1/ (config/urls.py)
internal_urlpatterns = [
    path("usage-events", views.InternalUsageEventsView.as_view(), name="internal-usage-events"),
    path("quota", views.InternalQuotaView.as_view(), name="internal-quota"),
]
