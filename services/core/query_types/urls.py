"""Routes of query types (decision 0035). Paths as in docs/openapi/core.yaml."""

from django.urls import path

from query_types import views

urlpatterns = [
    path("query-types", views.QueryTypeListView.as_view(), name="query-type-list"),
    path(
        "query-types/specialist-choices",
        views.SpecialistChoicesView.as_view(),
        name="query-type-specialist-choices",
    ),
    path("query-types/<uuid:id>", views.QueryTypeDetailView.as_view(), name="query-type-detail"),
]

internal_urlpatterns = [
    path("query-types", views.InternalQueryTypeListView.as_view(), name="internal-query-types"),
]
