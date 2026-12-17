"""Chat routes (B21), as in docs/openapi/chat.yaml (no trailing slash)."""

from django.urls import path

from conversations import views

urlpatterns = [
    path("v1/chat/conversations", views.ConversationCreateView.as_view()),
    path("v1/chat/messages", views.MessageCreateView.as_view()),
]
