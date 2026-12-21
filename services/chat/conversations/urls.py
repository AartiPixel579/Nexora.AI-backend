"""Chat routes (B21), as in docs/openapi/chat.yaml (no trailing slash)."""

from django.urls import path

from conversations import views

urlpatterns = [
    path("v1/chat/conversations", views.ConversationsView.as_view()),
    path("v1/chat/conversations/<uuid:id>", views.ConversationDetailView.as_view()),
    path("v1/chat/conversations/<uuid:id>/messages", views.ConversationMessagesView.as_view()),
    path("v1/chat/messages", views.MessageCreateView.as_view()),
]
