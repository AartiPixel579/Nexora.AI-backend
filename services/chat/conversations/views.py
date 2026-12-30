"""The chat API for the widget, clients' servers and the dashboard (B21; docs/openapi/chat.yaml).

    POST /v1/chat/conversations                start a conversation (returns the conversation token)
    POST /v1/chat/messages                     send a question, get the answer (JSON)
    POST /v1/chat/conversations/{id}/handoff   "Talk to the team" (decision 0035)
    GET  /v1/chat/conversations                chat history: the list (dashboard, secret key)
    GET  /v1/chat/conversations/{id}           one conversation
    GET  /v1/chat/conversations/{id}/messages  its messages, oldest first (?after= for polling)

Sources (where an answer came from) are saved with every answer (decision 0032):
- dashboard users (owner, agent) and secret keys always get them back;
- the widget only when the company's owner switched on `show_sources` (tenant settings),
  otherwise "sources": [] - not even hidden in the response.

For every question:
1. the privacy layers mask personal data, before anything is saved or sent to the AI model;
2. the search (B20) finds the company's relevant knowledge;
3. nothing relevant -> "I don't know" (no guessing), counted as an unanswered question;
   otherwise the AI model writes the answer from those passages only;
4. the answer is scanned for personal data too (privacy layer 6) before it is saved and sent;
5. usage events go to core for analytics and plan limits (B31).

A person in the chat (decision 0035, handoff.py), while human_handoff is on: no answer in
the knowledge, the visitor asking for a person (also POST .../handoff, "Talk to the team"),
or a sensitive topic hands the question over: sorted into a query type, a ticket in core,
"I'm connecting you…" and "… has joined" / "… team is busy". core-service then delivers the
specialist's replies and the "joined / left" messages through internal_views.py; while the
conversation is handed_off the bot does not answer (202).
Not yet: streaming word by word, quota check.
The slow calls (core, the AI model) run outside database transactions.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.decorators import method_decorator
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.exceptions import (
    AuthenticationFailed,
    NotFound,
    PermissionDenied,
    ValidationError,
)
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from conversations import answer as answers
from conversations import core_client, handoff, languages, pictures, small_talk, tokens
from conversations.clients import Client, client_from
from conversations.models import Conversation, Message
from conversations.serializers import (
    ChatReplySerializer,
    ConversationFilterSerializer,
    ConversationSerializer,
    CreateConversationRequestSerializer,
    CreateConversationResponseSerializer,
    HandoffRequestSerializer,
    HandoffResponseSerializer,
    ImageUrlSerializer,
    MessageFilterSerializer,
    MessageSerializer,
    SendMessageRequestSerializer,
)
from platform_common import audit
from platform_common.errors import Conflict, ServiceUnavailable
from platform_common.pagination import PagePagination
from platform_common.privacy import protect
from platform_common.tenancy.db import tenant_transaction
from platform_common.user_token import (
    ADMIN,
    AGENT,
    OWNER,
    DashboardUser,
    UserTokenAuthentication,
)
from retrieval.embedder import EmbeddingUnavailable
from retrieval.search import search

MAX_SOURCES = 3
# Dashboard roles that may read chat history and its sources (contract x-roles; agents
# need it for handoffs)
# Who could read conversations before decision 0033; since then the token's permissions
# decide ("conversations.view", the owner ticks it per role)
HISTORY_ROLES = (OWNER, AGENT)
# Who had the Handoff inbox before decision 0033 (tokens without permissions)
HANDOFF_ROLES = (OWNER, ADMIN, AGENT)
# Messages the history search looks in (decision 0038): what visitors, Mira and people wrote
SEARCHED_ROLES = (Message.Role.USER, Message.Role.ASSISTANT, Message.Role.AGENT)


logger = logging.getLogger(__name__)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class _ChatView(GenericAPIView):
    authentication_classes: list = []  # API keys are checked by core (clients.client_from)
    permission_classes = [AllowAny]


class ConversationsView(_ChatView):
    serializer_class = CreateConversationRequestSerializer

    @extend_schema(
        operation_id="chat_conversations_list",
        parameters=[ConversationFilterSerializer],
        responses={200: ConversationSerializer(many=True)},
    )
    def get(self, request):
        reader = _reader(request)  # the widget may not list conversations (403)
        filters = ConversationFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        chosen = filters.validated_data
        with tenant_transaction(reader.tenant_id):
            found = _with_counts(Conversation.objects.all())
            if "status" in chosen:
                found = found.filter(status=chosen["status"])
            if chosen.get("unanswered"):  # decision 0037
                found = found.filter(unanswered_count__gt=0)
            if "channel" in chosen:
                found = found.filter(channel=chosen["channel"])
            search = chosen.get("search", "").strip()
            if search:  # decision 0038: the masked text, so personal details never match
                found = found.filter(
                    Exists(
                        Message.objects.filter(
                            conversation=OuterRef("pk"),
                            role__in=SEARCHED_ROLES,
                            content__icontains=search,
                        )
                    )
                )
            if "from" in chosen:
                found = found.filter(last_message_at__gte=chosen["from"])
            if "to" in chosen:
                found = found.filter(created_at__lt=chosen["to"])
            found = found.order_by(F("last_message_at").desc(nulls_last=True), "-created_at", "-id")
            paginator = PagePagination()
            page = paginator.paginate_queryset(found, request, view=self)
            return paginator.get_paginated_response(ConversationSerializer(page, many=True).data)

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
        # The name model knows only English: in German, French, Spanish, Hindi or Portuguese
        # names are found only after "mein Name ist" & co.; in other languages not at all
        # (0009); unclear language: the English model.
        content = body.validated_data["content"]
        written_in = languages.detect(content)
        kind = small_talk.classify(content)
        question = content if kind is not None else protect(content, language=written_in).text

        with tenant_transaction(client.tenant_id):
            conversation = Conversation.objects.filter(id=conversation_id).first()
            if conversation is None:
                raise NotFound("Conversation not found.")
            if conversation.status == Conversation.Status.CLOSED:
                raise Conflict("This conversation is closed.")
            history = _history(conversation)  # before this message; already masked
            user_message = _save(conversation, Message.Role.USER, question)
            if written_in and written_in != conversation.language:
                # The visitor's language becomes the conversation's (decision 0030 update):
                # after "Hallo", a later "ok" or "123" is still answered in German
                Conversation.objects.filter(id=conversation.id).update(language=written_in)
            if conversation.status == Conversation.Status.HANDED_OFF:
                return Response(MessageSerializer(_out(user_message)).data, status=202)

        # 2-4. Small talk, or search and answer from the passages only (outside any
        # transaction). Replies follow the language of THIS message ("Hallo" -> German),
        # and when that is not clear ("ok", "123") the last clear language of the visitor
        # (the conversation's language; the company's default only before any).
        # (Detected on the text as typed; it is only read here, never saved or sent.)
        language = written_in or conversation.language
        unanswered = False
        model_answer = None
        rewrite_answer = None
        sources: list[dict] = []
        images: list[dict] = []  # pictures shown with the answer (decision 0041)
        basics = None
        reason = None  # a reason to hand over to a person (decision 0035)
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
                text, model_answer, reason = _small_talk_or_dont_know(question, basics, language)
                unanswered = model_answer is None or text == answers.dont_know(language)
            elif found is not None:
                basics = core_client.tenant_basics(client.tenant_id)
                passages = [(chunk.text, chunk.url) for chunk in found.chunks]
                # Passages of pictures may be shown to the visitor (decision 0041)
                image_names = core_client.image_sources(client.tenant_id)
                picture_passages = {
                    number: chunk.source_id
                    for number, chunk in enumerate(found.chunks, 1)
                    if chunk.source_id in image_names
                }
                system, content = answers.build_prompt(
                    question,
                    passages,
                    company=basics.display_name,
                    bot=basics.chatbot_name,
                    language=language,
                    history=history,
                    pictures={n: image_names[s] for n, s in picture_passages.items()},
                )
                if basics.human_handoff:  # the model also marks a reason to hand over
                    system += handoff.ANSWER_RULES
                model_answer = answers.GeminiAnswerer()(system, content)
                answer_text, reason = handoff.marked(model_answer.text)
                answer_text, images = pictures.chosen(answer_text, picture_passages, image_names)
                if reason == handoff.NO_GOOD_ANSWER:
                    unanswered = True
                    images = []
                # privacy layer 6: numbers, emails, IDs and cards in the answer are hidden.
                # Not names: the model never sees a visitor's name (the question is masked
                # first), so a "name" in an answer is a word of the company's text, in any
                # language ("Cadastre-se" was <PERSON_1>; 0009 update 2026-12-29)
                text = protect(
                    answer_text or answers.dont_know(language), language=language, names=False
                ).text
                # Links only from the passages (0025): invented or changed ones are removed
                text, removed = answers.only_known_links(text, answers.known_links(passages))
                if removed:
                    logger.info("Removed %s link(s) not found in the knowledge", removed)
                sources = _sources(found.chunks)
        except (EmbeddingUnavailable, answers.AnswerUnavailable) as exc:
            raise ServiceUnavailable(answers.unavailable(language)) from exc

        # 5. A person takes over (decision 0035): only while human_handoff is on
        escalated, sorting = False, None
        if basics is not None and basics.human_handoff:
            if reason is None and unanswered:
                reason = handoff.NO_GOOD_ANSWER
            if reason is not None:
                done = _hand_over(conversation, reason, question, history, language, basics)
                if done is not None:
                    answer_message, sorting, sources = done.answer, done.model_answer, []
                    escalated = True
        if not escalated:
            with tenant_transaction(client.tenant_id):
                answer_message = _save(
                    conversation,
                    Message.Role.ASSISTANT,
                    text,
                    sources,
                    unanswered=unanswered,
                    images=images,
                )

        # 6. Usage for analytics and plan limits (best effort)
        used = [a for a in (rewrite_answer, model_answer, sorting) if a is not None]
        _report(client, conversation, question, started, unanswered, used)

        show = bool(sources) and _client_sees_sources(client)
        return Response(
            ChatReplySerializer(
                {
                    "user_message": _out(user_message),
                    "answer": _out(answer_message, with_sources=show),
                    "escalated": escalated,
                }
            ).data
        )


class ConversationHandoffView(_ChatView):
    """ "Talk to the team" (decision 0035): the visitor asks for a person. Safe to call twice
    (the open ticket is returned)."""

    serializer_class = HandoffRequestSerializer

    @extend_schema(
        operation_id="chat_conversations_handoff",
        request=HandoffRequestSerializer,
        responses={200: HandoffResponseSerializer},
    )
    def post(self, request, id):
        client = client_from(request)
        if client.channel == "widget":
            _check_conversation_token(request, client, id)
        body = HandoffRequestSerializer(data=request.data or {})
        body.is_valid(raise_exception=True)
        basics = core_client.tenant_basics(client.tenant_id)
        if not basics.human_handoff:
            raise Conflict("Talking to a person is not available for this chat.")

        note = (body.validated_data.get("note") or "").strip()
        with tenant_transaction(client.tenant_id):
            conversation = Conversation.objects.filter(id=id).first()
            if conversation is None:
                raise NotFound("Conversation not found.")
            if conversation.status == Conversation.Status.CLOSED:
                raise Conflict("This conversation is closed.")
            if conversation.status == Conversation.Status.HANDED_OFF and conversation.ticket_id:
                return _handoff_response(conversation)
            history = _history(conversation)
            last_question = (
                conversation.messages.filter(role=Message.Role.USER)
                .order_by("-created_at")
                .values_list("content", flat=True)
                .first()
            )
        language = conversation.language
        if note:  # the visitor's note, masked like every message
            question = protect(note, language=languages.detect(note) or language).text
            with tenant_transaction(client.tenant_id):
                _save(conversation, Message.Role.USER, question)
        else:
            question = last_question or ""
        done = _hand_over(conversation, handoff.USER_REQUESTED, question, history, language, basics)
        if done is None:
            raise ServiceUnavailable(answers.unavailable(language))
        if done.model_answer is not None:  # only the sorting call's tokens: no new message
            _report(client, conversation, question, None, False, [done.model_answer])
        with tenant_transaction(client.tenant_id):
            conversation = Conversation.objects.get(id=id)
            return _handoff_response(conversation)


def _handoff_response(conversation) -> Response:
    conversation = _with_counts(Conversation.objects.filter(id=conversation.id)).get()
    return Response(
        HandoffResponseSerializer(
            {"conversation": conversation, "ticket_id": conversation.ticket_id}
        ).data
    )


def _hand_over(conversation, reason, question, history, language, basics):
    """handoff.hand_over(), or None if core could not open the ticket (then the visitor gets
    the normal answer and nothing is handed over)."""
    try:
        return handoff.hand_over(
            conversation,
            reason=reason,
            question=question,
            history=history,
            language=language,
            company=basics.display_name,
            save=_save,
            in_tenant=lambda: tenant_transaction(conversation.tenant_id),
        )
    except core_client.CoreUnavailable as exc:
        logger.warning("hand-over failed, answering as before: %s", exc)
        return None


class ConversationDetailView(_ChatView):
    @extend_schema(operation_id="chat_conversations_get", responses={200: ConversationSerializer})
    def get(self, request, id):
        reader = _reader(request, conversation_id=id)
        with tenant_transaction(reader.tenant_id):
            conversation = _with_counts(Conversation.objects.filter(id=id)).first()
            if conversation is None:
                raise NotFound("Conversation not found.")
            return Response(ConversationSerializer(conversation).data)


class ConversationMessagesView(_ChatView):
    @extend_schema(
        operation_id="chat_messages_list",
        parameters=[
            OpenApiParameter("page", int, required=False),
            OpenApiParameter("page_size", int, required=False),
            OpenApiParameter("after", str, required=False),
        ],
        responses={200: MessageSerializer(many=True)},
    )
    def get(self, request, id):
        reader = _reader(request, conversation_id=id)
        filters = MessageFilterSerializer(data=request.query_params)
        filters.is_valid(raise_exception=True)
        after = filters.validated_data.get("after")
        show = _reader_sees_sources(reader)  # may ask core: outside the transaction
        with tenant_transaction(reader.tenant_id):
            if not Conversation.objects.filter(id=id).exists():
                raise NotFound("Conversation not found.")
            messages = Message.objects.filter(conversation_id=id).order_by("created_at", "id")
            if after is not None:  # polling while a person is in the chat (decision 0035)
                messages = messages.filter(created_at__gt=after)
            paginator = PagePagination()
            page = paginator.paginate_queryset(messages, request, view=self)
            data = [_out(message, with_sources=show) for message in page]
        if reader.user is not None and after is None:  # polls are not audited again
            # Reading an end user's conversation is a sensitive read (decision 0014)
            _audit_view(reader.user, id, paginator.total)
        return paginator.get_paginated_response(MessageSerializer(data, many=True).data)


class ConversationImageView(_ChatView):
    """A short-lived link to a picture shown in this conversation (decision 0041). Only for
    pictures this conversation's answers showed: the widget cannot fetch the company's
    other pictures by guessing ids. Same readers as the messages."""

    @extend_schema(operation_id="chat_conversation_image", responses={200: ImageUrlSerializer})
    def get(self, request, id, source_id):
        reader = _reader(request, conversation_id=id)
        with tenant_transaction(reader.tenant_id):
            if not Conversation.objects.filter(id=id).exists():
                raise NotFound("Conversation not found.")
            shown = Message.objects.filter(
                conversation_id=id, images__contains=[{"knowledge_source_id": str(source_id)}]
            ).exists()
        if not shown:
            raise NotFound("This picture was not shown in this conversation.")
        try:
            link = core_client.image_url(reader.tenant_id, source_id)
        except core_client.CoreUnavailable as exc:
            raise ServiceUnavailable("The picture cannot be loaded right now.") from exc
        if link is None:
            raise NotFound("This picture is no longer available.")
        return Response(ImageUrlSerializer(link.__dict__).data)


@dataclass(frozen=True)
class Reader:
    """Who reads chat history: a dashboard user (owner, agent) or a company's API key."""

    tenant_id: uuid.UUID
    user: DashboardUser | None = None
    client: Client | None = None


def _reader_sees_sources(reader: Reader) -> bool:
    """The dashboard always; API keys as in _client_sees_sources (decision 0032)."""
    return reader.user is not None or _client_sees_sources(reader.client)


def _client_sees_sources(client: Client) -> bool:
    """A secret key always (the company's own server); the widget only when the owner
    switched on show_sources. Asked from core's settings cache each time, so a change
    reaches the next answer."""
    if client.channel != "widget":
        return True
    return core_client.tenant_basics(client.tenant_id).show_sources


def _reader(request, conversation_id: uuid.UUID | None = None) -> Reader:
    """The dashboard (Bearer token with the permission conversations.view, decision 0033), a
    secret key, or the widget with the conversation token of this one conversation.
    Lists: no widget (403).

    One conversation that was handed over to a person can also be read with handoff.view
    (the Handoff inbox, decision 0033 update): an Admin specialist answers it without reading
    every other conversation."""
    login = UserTokenAuthentication().authenticate(request)  # 401 for a bad token
    if login is not None:
        user = login[0]
        if not user.can("conversations.view", roles_before=HISTORY_ROLES):
            handed_over = (
                conversation_id is not None
                and user.can("handoff.view", roles_before=HANDOFF_ROLES)
                and _was_handed_over(user.tenant_id, conversation_id)
            )
            if not handed_over:
                raise PermissionDenied("Your role does not allow this action.")
        return Reader(tenant_id=user.tenant_id, user=user)
    client = client_from(request)
    if client.channel == "widget":
        if conversation_id is None:
            raise PermissionDenied("The widget cannot list conversations.")
        _check_conversation_token(request, client, conversation_id)
    return Reader(tenant_id=client.tenant_id, client=client)


def _was_handed_over(tenant_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
    """A ticket is open for it now, or core's handoff events wrote into it before."""
    with tenant_transaction(tenant_id):
        return (
            Conversation.objects.filter(id=conversation_id)
            .filter(
                Q(ticket_id__isnull=False)
                | Q(messages__role=Message.Role.SYSTEM, messages__event_id__isnull=False)
            )
            .exists()
        )


def _with_counts(conversations):
    """message_count, and for the dashboard list (decision 0037) unanswered_count and the
    visitor's first question (already masked)."""
    first_question = (
        Message.objects.filter(conversation=OuterRef("pk"), role=Message.Role.USER)
        .order_by("created_at", "id")
        .values("content")[:1]
    )
    return conversations.annotate(
        message_count=Count("messages"),
        unanswered_count=Count("messages", filter=Q(messages__unanswered=True)),
        first_question=Subquery(first_question),
    )


def _audit_view(user: DashboardUser, conversation_id, message_count: int) -> None:
    """conversation.viewed in core's audit log, sent in the background: a slow or
    unreachable core never slows the dashboard down (the client retries and logs)."""
    event = audit.event(
        "conversation.viewed",
        actor=audit.user(user.id),
        target=("conversation", conversation_id),
        metadata={"role": user.role, "message_count": message_count},
    )
    threading.Thread(target=audit.send, args=(user.tenant_id, event), daemon=True).start()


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
    (small_talk.py, step 2), or - while human_handoff is on - a request for a person or a
    sensitive topic (decision 0035). (text, model answer or None, hand-over reason or None).
    If the model cannot be reached, the usual "don't know" answer: nothing is lost, there
    was nothing to answer from."""
    system, content = answers.build_small_talk_prompt(
        question, company=basics.display_name, bot=basics.chatbot_name, language=language
    )
    if basics.human_handoff:
        system += handoff.SMALL_TALK_RULES
    try:
        model_answer = answers.GeminiAnswerer()(system, content)
    except answers.AnswerUnavailable:
        return answers.dont_know(language), None, None
    _, reason = handoff.marked(model_answer.text)
    if reason is not None:
        return answers.dont_know(language), model_answer, reason
    reply = answers.small_talk_reply(model_answer)
    if reply is None:
        return answers.dont_know(language), model_answer, None
    # privacy layer 6, as for every answer: no names (see above)
    reply = protect(reply, language=language, names=False).text
    return reply, model_answer, None


def _check_conversation_token(request, client: Client, conversation_id: uuid.UUID) -> None:
    """The widget may only use the conversation its token was made for."""
    try:
        claims = tokens.check(request.headers.get("X-Conversation-Token"))
    except tokens.TokenInvalid as exc:
        raise AuthenticationFailed(str(exc)) from exc
    if claims.conversation_id != conversation_id or claims.tenant_id != client.tenant_id:
        raise AuthenticationFailed("The conversation token is not for this conversation.")


def _save(
    conversation: Conversation,
    role: str,
    text: str,
    sources=None,
    unanswered: bool = False,
    images=None,
) -> Message:
    message = Message.objects.create(
        tenant_id=conversation.tenant_id,
        conversation=conversation,
        role=role,
        content=text,
        sources=sources or [],
        images=images or [],
        unanswered=unanswered,
    )
    Conversation.objects.filter(id=conversation.id).update(last_message_at=timezone.now())
    return message


def _out(message: Message, *, with_sources: bool = False) -> dict:
    """A message as the API returns it. Sources only when the reader may see them (0032)."""
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "role": message.role,
        "content": message.content,
        "sources": message.sources if with_sources else [],
        "images": message.images,
        "agent_id": message.agent_id,
        "agent_name": message.agent_name,
        "unanswered": message.unanswered,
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
    events = []
    if started is not None:  # a visitor's message (None: only AI tokens, e.g. "Talk to the team")
        events = [
            {"type": "message", "value": 1, **base},
            {
                "type": "response_time_ms",
                "value": int((time.monotonic() - started) * 1000),
                **base,
            },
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
