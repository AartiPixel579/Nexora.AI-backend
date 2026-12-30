"""Internal endpoints for core-service: a person in the chat (decision 0035, chat.yaml).

    POST /internal/v1/conversations/{id}/agent-messages   a specialist's reply (B22)
    POST /internal/v1/conversations/{id}/handoff-events   joined / busy / left / reopened

Only core-service may call these, with a service token (X-Service-Token, B04) that carries
the tenant; Row-Level Security applies through tenant_transaction. User logins and API keys
are not accepted.
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from conversations import handoff_texts
from conversations.models import Conversation, Message
from conversations.serializers import (
    AgentMessageRequestSerializer,
    AgentMessageResponseSerializer,
    HandoffEventRequestSerializer,
    MessageSerializer,
)
from platform_common.errors import Conflict
from platform_common.tenancy.db import tenant_transaction
from platform_common.tenancy.service_token import ServiceIdentity, ServiceTokenAuthentication

ALLOWED_CALLERS = frozenset({"core-service"})
CLOSED = "This conversation is closed."


class IsCoreService(BasePermission):
    """A valid service token from core-service, for one tenant."""

    message = "Only core-service may call this endpoint."

    def has_permission(self, request, view) -> bool:
        caller = request.user
        return (
            isinstance(caller, ServiceIdentity)
            and caller.service in ALLOWED_CALLERS
            and caller.tenant_id is not None
        )


class InternalView(GenericAPIView):
    authentication_classes = [ServiceTokenAuthentication]
    permission_classes = [IsCoreService]


def _conversation(conversation_id) -> Conversation:
    conversation = Conversation.objects.select_for_update().filter(id=conversation_id).first()
    if conversation is None:
        raise NotFound("Conversation not found.")
    return conversation


def _out(message: Message) -> dict:
    """Internal answers: no sources (chat.yaml, Message.sources)."""
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "role": message.role,
        "content": message.content,
        "sources": [],
        "images": [],
        "agent_id": message.agent_id,
        "agent_name": message.agent_name,
        "created_at": message.created_at,
    }


class AgentMessageView(InternalView):
    """The specialist's reply goes into the chat. The visitor reads it at the next poll."""

    serializer_class = AgentMessageRequestSerializer

    @extend_schema(
        operation_id="internal_agent_messages_create",
        responses={201: AgentMessageResponseSerializer},
    )
    def post(self, request, id):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        with tenant_transaction(request.user.tenant_id):
            conversation = _conversation(id)
            if conversation.status == Conversation.Status.CLOSED:
                raise Conflict(CLOSED)
            # Stored as the specialist wrote it: it is the company's own reply, and the
            # visitor must read the real details (0012 delivers "the real reply"; core keeps
            # only a masked copy in the ticket history). The visitor's own messages stay
            # masked as before.
            message = Message.objects.create(
                tenant_id=conversation.tenant_id,
                conversation=conversation,
                role=Message.Role.AGENT,
                content=data["message"],
                agent_id=data["agent"]["id"],
                agent_name=data["agent"]["name"],
            )
            Conversation.objects.filter(id=conversation.id).update(last_message_at=timezone.now())
        return Response(
            AgentMessageResponseSerializer({"message_id": message.id}).data,
            status=status.HTTP_201_CREATED,
        )


class HandoffEventView(InternalView):
    """A system message for the visitor, and the conversation's status:
    assigned / waiting / reopened -> handed_off (the bot is quiet), resolved -> active."""

    serializer_class = HandoffEventRequestSerializer

    @extend_schema(
        operation_id="internal_handoff_events_create",
        responses={200: MessageSerializer, 201: MessageSerializer},
    )
    def post(self, request, id):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        with tenant_transaction(request.user.tenant_id):
            done = Message.objects.filter(event_id=data["event_id"]).first()
            if done is not None:  # a retry: already written
                return Response(MessageSerializer(_out(done)).data, status=status.HTTP_200_OK)
            conversation = _conversation(id)
            if conversation.status == Conversation.Status.CLOSED:
                raise Conflict(CLOSED)
            event = data["event"]
            agent = data.get("agent")
            text = handoff_texts.system_text(
                event,
                conversation.language,
                agent=agent["name"] if agent else None,
                team=data.get("query_type_name"),
            )
            try:
                with transaction.atomic():
                    message = Message.objects.create(
                        tenant_id=conversation.tenant_id,
                        conversation=conversation,
                        role=Message.Role.SYSTEM,
                        content=text,
                        event_id=data["event_id"],
                    )
            except IntegrityError:  # the same event at the same moment
                message = Message.objects.get(event_id=data["event_id"])
                return Response(MessageSerializer(_out(message)).data, status=status.HTTP_200_OK)
            resolved = event == handoff_texts.RESOLVED
            Conversation.objects.filter(id=conversation.id).update(
                status=Conversation.Status.ACTIVE if resolved else Conversation.Status.HANDED_OFF,
                ticket_id=None if resolved else data["ticket_id"],
                last_message_at=timezone.now(),
            )
        return Response(MessageSerializer(_out(message)).data, status=status.HTTP_201_CREATED)
