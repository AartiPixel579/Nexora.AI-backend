"""Chat routes (B21), as in docs/openapi/chat.yaml (no trailing slash)."""

from django.urls import path

from conversations import internal_views, views

urlpatterns = [
    path("v1/chat/conversations", views.ConversationsView.as_view()),
    path("v1/chat/conversations/<uuid:id>", views.ConversationDetailView.as_view()),
    path("v1/chat/conversations/<uuid:id>/messages", views.ConversationMessagesView.as_view()),
    path("v1/chat/conversations/<uuid:id>/handoff", views.ConversationHandoffView.as_view()),
    path(
        "v1/chat/conversations/<uuid:id>/images/<uuid:source_id>",
        views.ConversationImageView.as_view(),
    ),
    path("v1/chat/messages", views.MessageCreateView.as_view()),
    # core-service -> chat (decision 0035)
    path(
        "internal/v1/conversations/<uuid:id>/agent-messages",
        internal_views.AgentMessageView.as_view(),
    ),
    path(
        "internal/v1/conversations/<uuid:id>/handoff-events",
        internal_views.HandoffEventView.as_view(),
    ),
]
