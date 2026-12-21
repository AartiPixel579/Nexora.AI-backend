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

import logging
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
from conversations import core_client, small_talk, tokens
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


logger = logging.getLogger(__name__)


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

        # 1. Privacy first: only the masked text is ever saved or sent to the AI model.
        # Whole-message small talk ("hello", "नमस्ते") is checked on the text as typed: it is
        # made only of known phrases, so it holds no personal data, and the privacy layers
        # would otherwise take "Namaste ji" for a name (<PERSON_1>).
        content = body.validated_data["content"]
        kind = small_talk.classify(content)
        question = content if kind is not None else protect(content).text

        with tenant_transaction(client.tenant_id):
            conversation = Conversation.objects.filter(id=conversation_id).first()
            if conversation is None:
                raise NotFound("Conversation not found.")
            if conversation.status == Conversation.Status.CLOSED:
                raise Conflict("This conversation is closed.")
            history = _history(conversation)  # before this message; already masked
            user_message = _save(conversation, Message.Role.USER, question)
            if conversation.status == Conversation.Status.HANDED_OFF:
                return Response(MessageSerializer(_out(user_message)).data, status=202)

        # 2-4. Small talk, or search and answer from the passages only (outside any
        # transaction)
        language = conversation.language
        unanswered = False
        model_answer = None
        rewrite_answer = None
        sources: list[dict] = []
        try:
            if kind is not None:  # "hello", "thanks", "bye": no search, no AI call
                basics = core_client.tenant_basics(client.tenant_id)
                text = small_talk.reply(
                    kind, language, bot=basics.chatbot_name, company=basics.display_name
                )
                found = None
            else:
                # A follow-up ("which articles are about this?") becomes a complete
                # question from the last messages, so the search knows what "this" is
                search_question, rewrite_answer = _complete_question(question, history)
                found = search(client.tenant_id, search_question)
            if found is not None and not found.relevant:
                basics = core_client.tenant_basics(client.tenant_id)
                text, model_answer = _small_talk_or_dont_know(question, basics, language)
                unanswered = model_answer is None or text == answers.dont_know(language)
            elif found is not None:
                basics = core_client.tenant_basics(client.tenant_id)
                system, content = answers.build_prompt(
                    question,
                    [chunk.text for chunk in found.chunks],
                    company=basics.display_name,
                    bot=basics.chatbot_name,
                    language=language,
                    history=history,
                )
                model_answer = answers.GeminiAnswerer()(system, content)
                text = protect(model_answer.text).text  # privacy layer 6
                sources = _sources(found.chunks)
        except (EmbeddingUnavailable, answers.AnswerUnavailable) as exc:
            raise ServiceUnavailable(answers.unavailable(language)) from exc

        with tenant_transaction(client.tenant_id):
            answer_message = _save(conversation, Message.Role.ASSISTANT, text, sources)

        # 5. Usage for analytics and plan limits (best effort)
        used = [answer for answer in (rewrite_answer, model_answer) if answer is not None]
        _report(client, conversation, question, started, unanswered, used)

        return Response(
            ChatReplySerializer(
                {
                    "user_message": _out(user_message),
                    "answer": _out(answer_message),
                    "escalated": False,
                }
            ).data
        )


def _history(conversation) -> list[tuple[str, str]]:
    """The last messages before this one, oldest first: [(role, masked text), ...]."""
    roles = [Message.Role.USER, Message.Role.ASSISTANT, Message.Role.AGENT]
    recent = conversation.messages.filter(role__in=roles).order_by("-created_at")
    return [(m.role, m.content) for m in reversed(recent[: answers.HISTORY_MESSAGES])]


def _complete_question(question: str, history):
    """(question to search for, model answer or None). Without earlier messages there is
    nothing to complete. If the model cannot be reached, the question as asked: the
    search still runs, it only does not know what "this" refers to."""
    if not history:
        return question, None
    system, content = answers.build_rewrite_prompt(history, question)
    try:
        rewrite = answers.GeminiAnswerer()(system, content)
    except answers.AnswerUnavailable:
        logger.warning("follow-up question not completed: no model available")
        return question, None
    return answers.rewritten_question(rewrite, question), rewrite


def _small_talk_or_dont_know(question: str, basics, language: str):
    """The search found nothing: the model only decides whether this is small talk
    (small_talk.py, step 2). (text, model answer or None). If the model cannot be reached,
    the usual "don't know" answer: nothing is lost, there was nothing to answer from."""
    system, content = answers.build_small_talk_prompt(
        question, company=basics.display_name, bot=basics.chatbot_name, language=language
    )
    try:
        model_answer = answers.GeminiAnswerer()(system, content)
    except answers.AnswerUnavailable:
        return answers.dont_know(language), None
    reply = answers.small_talk_reply(model_answer)
    if reply is None:
        return answers.dont_know(language), model_answer
    return protect(reply).text, model_answer  # privacy layer 6, as for every answer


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


def _report(client, conversation, question, started, unanswered, model_answers) -> None:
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
    if model_answers:  # the follow-up rewrite and the answer together
        input_tokens = sum(answer.input_tokens for answer in model_answers)
        output_tokens = sum(answer.output_tokens for answer in model_answers)
        events.append(
            {
                "type": "llm_tokens",
                "value": input_tokens + output_tokens,
                "metadata": {
                    "input": input_tokens,
                    "output": output_tokens,
                    "model": model_answers[-1].model,
                },
                **base,
            }
        )
    core_client.report_usage(client.tenant_id, events)
