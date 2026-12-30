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
        "knowledge-sources/<uuid:id>/requests",
        views.SourceRequestView.as_view(),
        name="source-requests",
    ),
    path(
        "knowledge-sources/<uuid:id>/requests/<uuid:request_id>/approve",
        views.ApproveRequestView.as_view(),
        name="source-request-approve",
    ),
    path(
        "knowledge-sources/<uuid:id>/requests/<uuid:request_id>/reject",
        views.RejectRequestView.as_view(),
        name="source-request-reject",
    ),
]

# Mounted at /internal/v1/ (config/urls.py): for the ingestion worker; pictures for chat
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
    path(
        "knowledge-sources/<uuid:id>/purged",
        internal_views.InternalPurgedView.as_view(),
        name="internal-source-purged",
    ),
    # chat-service (decision 0041)
    path(
        "knowledge-images", internal_views.InternalImageListView.as_view(), name="internal-images"
    ),
    path(
        "knowledge-images/<uuid:id>/url",
        internal_views.InternalImageUrlView.as_view(),
        name="internal-image-url",
    ),
]
