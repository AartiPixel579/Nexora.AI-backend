"""Routes of the api_keys app (B11). Paths as in docs/openapi/core.yaml (no trailing slash)."""

from django.urls import path

from api_keys import internal_views, views

# Mounted at /v1/ (config/urls.py)
urlpatterns = [
    path("api-keys", views.ApiKeyListView.as_view(), name="api-key-list"),
    path("api-keys/<uuid:id>", views.ApiKeyDetailView.as_view(), name="api-key-detail"),
    path("api-keys/<uuid:id>/rotate", views.RotateApiKeyView.as_view(), name="api-key-rotate"),
    path("api-keys/<uuid:id>/revoke", views.RevokeApiKeyView.as_view(), name="api-key-revoke"),
]

# Mounted at /internal/v1/ (config/urls.py)
internal_urlpatterns = [
    path(
        "api-keys/verify",
        internal_views.InternalVerifyApiKeyView.as_view(),
        name="internal-api-key-verify",
    ),
]
