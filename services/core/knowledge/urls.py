"""Routes of the knowledge app (B13). Paths as in docs/openapi/core.yaml (no trailing slash)."""

from django.urls import path

from knowledge import internal_views, views

# Mounted at /v1/ (config/urls.py)
urlpatterns = [
    path("knowledge-sources", views.KnowledgeSourceListView.as_view(), name="source-list"),
    path("knowledge-sources/upload-url", views.UploadUrlView.as_view(), name="source-upload-url"),
    path(
        "knowledge-sources/<uuid:id>",
        views.KnowledgeSourceDetailView.as_view(),
        name="source-detail",
    ),
    path(
        "knowledge-sources/<uuid:id>/new-version",
        views.NewVersionView.as_view(),
        name="source-new-version",
    ),
    path(
        "knowledge-sources/<uuid:id>/preview",
        views.SourcePreviewView.as_view(),
        name="source-preview",
    ),
    path("knowledge-sources/<uuid:id>/approve", views.ApproveView.as_view(), name="source-approve"),
    path("knowledge-sources/<uuid:id>/reject", views.RejectView.as_view(), name="source-reject"),
    path(
        "knowledge-sources/<uuid:id>/versions",
        views.SourceVersionListView.as_view(),
        name="source-versions",
    ),
    path(
        "knowledge-sources/<uuid:id>/versions/<int:version>/restore",
        views.RestoreVersionView.as_view(),
        name="source-version-restore",
    ),
]

# Mounted at /internal/v1/ (config/urls.py): only for the ingestion worker
internal_urlpatterns = [
    path(
        "knowledge-sources/<uuid:id>",
        internal_views.InternalSourceView.as_view(),
        name="internal-source",
    ),
    path(
        "knowledge-sources/<uuid:id>/status",
        internal_views.InternalStatusView.as_view(),
        name="internal-source-status",
    ),
]
