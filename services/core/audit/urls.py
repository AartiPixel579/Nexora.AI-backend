"""Routes of the audit log (B29). Paths as in docs/openapi/core.yaml (no trailing slash)."""

from django.urls import path

from audit import views

# Mounted at /v1/ (config/urls.py)
urlpatterns = [
    path("audit-logs", views.AuditLogView.as_view(), name="audit-logs"),
]

# Mounted at /internal/v1/ (config/urls.py)
internal_urlpatterns = [
    path("audit-events", views.InternalAuditEventsView.as_view(), name="internal-audit-events"),
]
