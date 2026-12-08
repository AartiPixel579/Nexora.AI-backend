"""Routes of knowledge candidates (B25). Paths as in docs/openapi/core.yaml (no trailing slash)."""

from django.urls import path

from knowledge_candidates import views

# Mounted at /v1/ (config/urls.py)
urlpatterns = [
    path("knowledge-candidates", views.CandidateListView.as_view(), name="candidate-list"),
    path(
        "knowledge-candidates/<uuid:id>",
        views.CandidateDetailView.as_view(),
        name="candidate-detail",
    ),
    path(
        "knowledge-candidates/<uuid:id>/approve",
        views.ApproveView.as_view(),
        name="candidate-approve",
    ),
    path(
        "knowledge-candidates/<uuid:id>/reject",
        views.RejectView.as_view(),
        name="candidate-reject",
    ),
]
