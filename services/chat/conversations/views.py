"""The chat API for the widget and clients' servers (B21 first part; docs/openapi/chat.yaml).

    POST /v1/chat/conversations   start a conversation (returns the conversation token)
    POST /v1/chat/messages        send a question, get the answer with its sources (JSON)

For every question:
1. the privacy layers mask personal data, before anything is saved or sent to the AI model;
2. the search (B20) finds the company's relevant knowledge;
3. nothing relevant -> "I don't know" (no guessing), counted as an unanswered question;
   otherwise the AI model writes the answer from those passages only;
4. the answer is scanned for personal data too (privacy layer 6) before it is saved and sent;
5. usage events go to core for analytics and plan limits (B31).

Not yet (later parts of B21/B23): streaming word by word, quota check, handoff to a human.
The slow calls (core, the AI model) run outside database transactions.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

from django.db import transaction
from django.utils import timezone
from django.utils.decorators import method_decorator
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, NotFound, ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from conversations import answer as answers
from conversations import core_client, tokens
from conversations.clients import Client, client_from
from conversations.models import Conversation, Message
from conversations.serializers import (
    ChatReplySerializer,
    CreateConversationRequestSerializer,
    CreateConversationResponseSerializer,
    MessageSerializer,
    SendMessageRequestSerializer,
)
from platform_common.errors import Conflict, ServiceUnavailable
from platform_common.privacy import protect
from platform_common.tenancy.db import tenant_transaction
from retrieval.embedder import EmbeddingUnavailable
from retrieval.search import search

MAX_SOURCES = 3


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class _ChatView(GenericAPIView):
    authentication_classes: list = []  # API keys are checked by core (clients.client_from)
    permission_classes = [AllowAny]


class ConversationCreateView(_ChatView):
    serializer_class = CreateConversationRequestSerializer

    @extend_schema(
        operation_id="chat_conversations_create",
        request=CreateConversationRequestSerializer,
        responses={201: CreateConversationResponseSerializer},
    )
    def post(self, request):
        client = client_from(request)
        body = CreateConversationRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        basics = core_client.tenant_basics(client.tenant_id)
        language = body.validated_data.get("language") or basics.default_language
        if language not in basics.languages:
            raise ValidationError({"language": [f"Must be one of {', '.join(basics.languages)}."]})

        with tenant_transaction(client.tenant_id):
            conversation = Conversation.objects.create(
                tenant_id=client.tenant_id,
                api_key_id=client.api_key_id,
                channel=client.channel,
                language=language,
                external_ref=body.validated_data.get("external_ref"),
            )
        token, expires_at = tokens.create(conversation.id, client.tenant_id, client.api_key_id)
        return Response(
            CreateConversationResponseSerializer(
                {
                    "conversation": conversation,
                    "conversation_token": token,
                    "expires_at": expires_at,
                }
            ).data,
            status=status.HTTP_201_CREATED,
        )


class MessageCreateView(_ChatView):
    serializer_class = SendMessageRequestSerializer

    @extend_schema(
        operation_id="chat_messages_send",
        request=SendMessageRequestSerializer,
        responses={
            200: ChatReplySerializer,
            202: OpenApiResponse(MessageSerializer, description="Saved for the agent."),
        },
    )
    def post(self, request):
        started = time.monotonic()
        client = client_from(request)
        body = SendMessageRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        conversation_id = body.validated_data["conversation_id"]
        if client.channel == "widget":
            _check_conversation_token(request, client, conversation_id)

        # 1. Privacy first: only the masked text is ever saved or sent to the AI model
        question = protect(body.validated_data["content"]).text

        with tenant_transaction(client.tenant_id):
            conversation = Conversation.objects.filter(id=conversation_id).first()
            if conversation is None:
                raise NotFound("Conversation not found.")
            if conversation.status == Conversation.Status.CLOSED:
                raise Conflict("This conversation is closed.")
            user_message = _save(conversation, Message.Role.USER, question)
            if conversation.status == Conversation.Status.HANDED_OFF:
                return Response(MessageSerializer(_out(user_message)).data, status=202)

        # 2-4. Search, then answer from the passages only (outside any transaction)
        language = conversation.language
        unanswered = False
        model_answer = None
        try:
            found = search(client.tenant_id, question)
            if not found.relevant:
                unanswered = True
                text, sources = answers.dont_know(language), []
            else:
                basics = core_client.tenant_basics(client.tenant_id)
                system, content = answers.build_prompt(
                    question,
                    [chunk.text for chunk in found.chunks],
                    company=basics.display_name,
                    bot=basics.chatbot_name,
                    language=language,
                )
                model_answer = answers.GeminiAnswerer()(system, content)
                text = protect(model_answer.text).text  # privacy layer 6
                sources = _sources(found.chunks)
        except (EmbeddingUnavailable, answers.AnswerUnavailable) as exc:
            raise ServiceUnavailable(answers.unavailable(language)) from exc

        with tenant_transaction(client.tenant_id):
            answer_message = _save(conversation, Message.Role.ASSISTANT, text, sources)

        # 5. Usage for analytics and plan limits (best effort)
        _report(client, conversation, question, started, unanswered, model_answer)

        return Response(
            ChatReplySerializer(
                {
                    "user_message": _out(user_message),
                    "answer": _out(answer_message),
                    "escalated": False,
                }
            ).data
        )


def _check_conversation_token(request, client: Client, conversation_id: uuid.UUID) -> None:
    """The widget may only use the conversation its token was made for."""
    try:
        claims = tokens.check(request.headers.get("X-Conversation-Token"))
    except tokens.TokenInvalid as exc:
        raise AuthenticationFailed(str(exc)) from exc
    if claims.conversation_id != conversation_id or claims.tenant_id != client.tenant_id:
        raise AuthenticationFailed("The conversation token is not for this conversation.")


def _save(conversation: Conversation, role: str, text: str, sources=None) -> Message:
    message = Message.objects.create(
        tenant_id=conversation.tenant_id,
        conversation=conversation,
        role=role,
        content=text,
        sources=sources or [],
    )
    Conversation.objects.filter(id=conversation.id).update(last_message_at=timezone.now())
    return message


def _out(message: Message) -> dict:
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "role": message.role,
        "content": message.content,
        "sources": message.sources,
        "created_at": message.created_at,
    }


def _sources(chunks) -> list[dict]:
    """Where the answer comes from: one entry per source and page, best first."""
    seen, sources = set(), []
    for chunk in chunks:
        key = (chunk.source_id, chunk.page_number)
        if key in seen:
            continue
        seen.add(key)
        title = (chunk.section[-1] if chunk.section else None) or chunk.url or "Document"
        sources.append(
            {
                "title": str(title)[:200],
                "url": chunk.url,
                "page": chunk.page_number,
                "knowledge_source_id": str(chunk.source_id),
            }
        )
        if len(sources) == MAX_SOURCES:
            break
    return sources


def _report(client, conversation, question, started, unanswered, model_answer) -> None:
    now = datetime.now(UTC).isoformat()
    base = {"occurred_at": now, "conversation_id": str(conversation.id)}
    events = [
        {"type": "message", "value": 1, **base},
        {"type": "response_time_ms", "value": int((time.monotonic() - started) * 1000), **base},
    ]
    if unanswered:
        events.append(
            {"type": "unanswered_question", "value": 1, "metadata": {"question": question}, **base}
        )
    if model_answer is not None:
        events.append(
            {
                "type": "llm_tokens",
                "value": model_answer.input_tokens + model_answer.output_tokens,
                "metadata": {
                    "input": model_answer.input_tokens,
                    "output": model_answer.output_tokens,
                    "model": model_answer.model,
                },
                **base,
            }
        )
    core_client.report_usage(client.tenant_id, events)
