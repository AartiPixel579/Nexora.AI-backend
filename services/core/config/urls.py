"""URL routes of this service. Each task adds its own endpoints here."""

from functools import wraps

from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from query_types.urls import internal_urlpatterns as query_types_internal

from api_keys.urls import internal_urlpatterns as api_keys_internal
from audit.urls import internal_urlpatterns as audit_internal
from config import views
from knowledge.urls import internal_urlpatterns as knowledge_internal
from tenant_settings.urls import internal_urlpatterns as settings_internal
from tickets.urls import internal_urlpatterns as tickets_internal
from usage.urls import internal_urlpatterns as usage_internal


def only_if_docs_enabled(view):
    """The docs pages answer 404 unless API_DOCS_ENABLED=true.

    They use no database, so they are not wrapped in a transaction (ATOMIC_REQUESTS).
    """

    @transaction.non_atomic_requests
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not settings.API_DOCS_ENABLED:
            raise Http404
        return view(request, *args, **kwargs)

    return wrapper


urlpatterns = [
    path("health/", views.health, name="health"),
    # Login, roles and users (B10)
    path("v1/", include("accounts.urls")),
    # Roles and permissions decided by the owner (decision 0033)
    path("v1/", include("roles.urls")),
    # API keys (B11)
    path("v1/", include("api_keys.urls")),
    # Tenant settings and the widget's branding (B12)
    path("v1/", include("tenant_settings.urls")),
    path("internal/v1/", include(settings_internal)),
    # Knowledge sources (B13)
    path("v1/", include("knowledge.urls")),
    path("internal/v1/", include(knowledge_internal)),
    # Tickets for human handoff (B22)
    path("v1/", include("tickets.urls")),
    path("internal/v1/", include(tickets_internal)),
    path("v1/", include("query_types.urls")),
    path("internal/v1/", include(query_types_internal)),
    # Knowledge candidates: learning from agent answers (B25)
    path("v1/", include("knowledge_candidates.urls")),
    # Audit log (B29)
    path("v1/", include("audit.urls")),
    path("internal/v1/", include(audit_internal)),
    # Usage analytics and quotas (B31)
    path("v1/", include("usage.urls")),
    path("internal/v1/", include(usage_internal)),
    path("v1/", include("notifications.urls")),
    path("internal/v1/", include(api_keys_internal)),  # decision 0010: key check for services
    # API docs (B06)
    path("v1/schema/", only_if_docs_enabled(SpectacularAPIView.as_view()), name="schema"),
    path(
        "v1/docs/",
        only_if_docs_enabled(SpectacularSwaggerView.as_view(url_name="schema")),
        name="docs",
    ),
]

# Errors outside DRF views (e.g. an unknown URL) use the same JSON error format
handler404 = "platform_common.errors.page_not_found"
handler500 = "platform_common.errors.server_error"
