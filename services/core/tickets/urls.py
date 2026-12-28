"""Routes of the tickets app (B22). Paths as in docs/openapi/core.yaml (no trailing slash)."""

from django.urls import path

from tickets import internal_views, views

# Mounted at /v1/ (config/urls.py)
urlpatterns = [
    path("tickets", views.TicketListView.as_view(), name="ticket-list"),
    path("tickets/<uuid:id>", views.TicketDetailView.as_view(), name="ticket-detail"),
    path("tickets/<uuid:id>/assign", views.AssignView.as_view(), name="ticket-assign"),
    path("tickets/<uuid:id>/replies", views.ReplyView.as_view(), name="ticket-replies"),
    path("tickets/<uuid:id>/resolve", views.ResolveView.as_view(), name="ticket-resolve"),
    path("tickets/<uuid:id>/reopen", views.ReopenView.as_view(), name="ticket-reopen"),
    path("tickets/<uuid:id>/events", views.TicketEventsView.as_view(), name="ticket-events"),
    path(
        "tickets/<uuid:id>/query-type",
        views.ChangeQueryTypeView.as_view(),
        name="ticket-change-query-type",
    ),
]

# Mounted at /internal/v1/ (config/urls.py): only for chat-service
internal_urlpatterns = [
    path("tickets", internal_views.InternalTicketCreateView.as_view(), name="internal-tickets"),
    path(
        "tickets/<uuid:id>/suggestion",
        internal_views.InternalSuggestionView.as_view(),
        name="internal-ticket-suggestion",
    ),
]
