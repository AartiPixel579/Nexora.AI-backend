"""Routes of the tenant_settings app (B12). Paths as in docs/openapi/core.yaml."""

from django.urls import path

from tenant_settings import views

# Mounted at /v1/ (config/urls.py)
urlpatterns = [
    path("tenant/settings", views.TenantSettingsView.as_view(), name="tenant-settings"),
    path("tenant/logo-upload-url", views.LogoUploadUrlView.as_view(), name="tenant-logo-upload"),
    path(
        "tenant/settings/versions",
        views.SettingsVersionListView.as_view(),
        name="tenant-settings-versions",
    ),
    path(
        "tenant/settings/versions/<int:version>",
        views.SettingsVersionDetailView.as_view(),
        name="tenant-settings-version",
    ),
    path(
        "tenant/settings/versions/<int:version>/rollback",
        views.RollbackView.as_view(),
        name="tenant-settings-rollback",
    ),
    path("widget/config", views.WidgetConfigView.as_view(), name="widget-config"),
]

# Mounted at /internal/v1/ (config/urls.py): for our other services
internal_urlpatterns = [
    path(
        "tenant/settings",
        views.InternalTenantSettingsView.as_view(),
        name="internal-tenant-settings",
    ),
]
