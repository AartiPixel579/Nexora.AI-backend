"""Decision 0035, chat side of a person in the chat: core-service delivers the specialist's
replies and tells the chat who joined, that the team is busy, or that the person left.
The visitor polls with ?after=."""

from __future__ import annotations

import time
import uuid

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from conversations import handoff_texts
from conversations.models import Conversation, Message
from platform_common.tenancy.db import tenant_transaction
from platform_common.tenancy.service_token import SERVICE_TOKEN_HEADER, create_service_token
from tests import test_chat_api as chat
from tests.test_chat_api import OTHER_TENANT, TENANT, ask, dashboard, start, widget

# The fakes of core-service, the AI model and the search (test_chat_api.py)
core, model, knowledge = chat.core, chat.model, chat.knowledge
pytestmark = pytest.mark.django_db(transaction=True)

AGENT = {"id": str(uuid.uuid4()), "name": "Priya"}
TICKET = str(uuid.uuid4())


def internal(tenant=TENANT, caller="core-service") -> APIClient:
    with override_settings(SERVICE_NAME=caller):  # the token's sender
        token = create_service_token("chat-service", tenant_id=tenant)
    client = APIClient()
    client.credentials(**{f"HTTP_{SERVICE_TOKEN_HEADER.upper().replace('-', '_')}": token})
    return client


def event(started, kind, client=None, **fields):
    body = {"event_id": str(uuid.uuid4()), "event": kind, "ticket_id": TICKET, **fields}
    return (client or internal()).post(
        f"/internal/v1/conversations/{started['conversation']['id']}/handoff-events",
        body,
        format="json",
    )


def agent_message(started, text="Your refund was sent today.", client=None):
    return (client or internal()).post(
        f"/internal/v1/conversations/{started['conversation']['id']}/agent-messages",
        {"message": text, "ticket_id": TICKET, "agent": AGENT},
        format="json",
    )


def conversation(started) -> Conversation:
    with tenant_transaction(TENANT):
        return Conversation.objects.get(id=started["conversation"]["id"])


def messages(started, after=None) -> list[dict]:
    url = f"/v1/chat/conversations/{started['conversation']['id']}/messages"
    if after:
        url += f"?after={after}"
    response = widget().get(url, HTTP_X_CONVERSATION_TOKEN=started["conversation_token"])
    assert response.status_code == 200, response.content
    return response.json()["items"]


# ---------------------------------------------------------------------
# Handoff events
# ---------------------------------------------------------------------
def test_joined_busy_and_left_are_written_and_set_the_status(core):
    started = start()

    busy = event(started, "waiting", query_type_name="Billing")
    assert busy.status_code == 201, busy.content
    assert busy.json()["role"] == "system"
    assert busy.json()["content"] == (
        "Our Billing team is busy right now. Please stay here; someone will reply in this chat."
    )
    assert conversation(started).status == "handed_off"
    assert str(conversation(started).ticket_id) == TICKET

    joined = event(started, "assigned", agent=AGENT, query_type_name="Billing")
    assert joined.json()["content"] == "Priya has joined the chat."

    left = event(started, "resolved", agent=AGENT)
    assert left.json()["content"] == "Priya has left the chat. You can keep asking me."
    assert conversation(started).status == "active"
    assert conversation(started).ticket_id is None

    reopened = event(started, "reopened")
    assert reopened.json()["content"] == "Your question was opened again; someone will reply here."
    assert conversation(started).status == "handed_off"


def test_the_ticket_shows_on_the_conversation(core):
    started = start()
    event(started, "waiting")

    response = dashboard().get(f"/v1/chat/conversations/{started['conversation']['id']}")

    assert response.json()["ticket_id"] == TICKET


def test_texts_follow_the_conversations_language(core):
    started = start(language="hi")

    response = event(started, "assigned", agent=AGENT)

    assert response.json()["content"] == "Priya चैट में शामिल हो गए हैं।"


@pytest.mark.parametrize("language", ["en", "hi", "es", "fr", "de"])
def test_every_language_has_every_text(language):
    for kind in handoff_texts.EVENTS:
        text = handoff_texts.system_text(kind, language, agent="Priya", team="Billing")
        assert "{" not in text
        if kind in (handoff_texts.ASSIGNED, handoff_texts.RESOLVED):
            assert "Priya" in text
    busy = handoff_texts.system_text("waiting", language, agent=None, team=None)
    assert busy == handoff_texts.NO_TEAM[language]


def test_an_unknown_language_gets_english():
    text = handoff_texts.system_text("assigned", "ja", agent="Priya", team=None)
    assert text == "Priya has joined the chat."


def test_without_a_type_name_the_team_is_busy(core):
    started = start()

    response = event(started, "waiting", query_type_name=None)

    assert response.json()["content"].startswith("Our team is busy right now.")


def test_the_same_event_twice_writes_once(core):
    started = start()
    body = {"event_id": str(uuid.uuid4()), "event": "assigned", "ticket_id": TICKET, "agent": AGENT}
    url = f"/internal/v1/conversations/{started['conversation']['id']}/handoff-events"

    first = internal().post(url, body, format="json")
    second = internal().post(url, body, format="json")

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    with tenant_transaction(TENANT):
        assert Message.objects.filter(role="system").count() == 1


def test_a_closed_conversation_is_409(core):
    started = start()
    with tenant_transaction(TENANT):
        Conversation.objects.filter(id=started["conversation"]["id"]).update(status="closed")

    assert event(started, "assigned", agent=AGENT).status_code == 409
    assert agent_message(started).status_code == 409


def test_an_unknown_event_is_400(core):
    assert event(start(), "exploded").status_code == 400


# ---------------------------------------------------------------------
# Who may call
# ---------------------------------------------------------------------
def test_only_core_service_may_call(core):
    started = start()

    assert event(started, "waiting", client=APIClient()).status_code == 401
    assert event(started, "waiting", client=internal(caller="forms-service")).status_code == 403
    assert agent_message(started, client=internal(caller="voice-service")).status_code == 403
    assert event(started, "waiting", client=internal(tenant=None)).status_code == 403


def test_another_tenants_conversation_is_not_found(core):
    started = start()

    assert event(started, "waiting", client=internal(OTHER_TENANT)).status_code == 404
    assert agent_message(started, client=internal(OTHER_TENANT)).status_code == 404


def test_api_keys_cannot_call_the_internal_endpoints(core):
    started = start()

    assert event(started, "waiting", client=widget()).status_code == 401


# ---------------------------------------------------------------------
# The specialist's reply
# ---------------------------------------------------------------------
def test_the_specialists_reply_reaches_the_visitor(core):
    started = start()
    event(started, "assigned", agent=AGENT)

    response = agent_message(started)

    assert response.status_code == 201, response.content
    last = messages(started)[-1]
    assert last["role"] == "agent"
    assert last["content"] == "Your refund was sent today."
    assert last["agent"] == AGENT
    assert last["sources"] == []
    assert str(last["id"]) == response.json()["message_id"]


def test_while_handed_off_the_bot_stays_quiet(core, model, knowledge):
    started = start()
    event(started, "assigned", agent=AGENT)

    response = ask(started, "Any news on my refund?")

    assert response.status_code == 202
    assert model.calls == []


def test_after_the_person_left_the_bot_answers_again(core, model, knowledge):
    started = start()
    event(started, "assigned", agent=AGENT)
    event(started, "resolved", agent=AGENT)

    response = ask(started, "How long do returns take?")

    assert response.status_code == 200
    assert response.json()["answer"]["role"] == "assistant"


def test_other_messages_have_no_agent(core, model, knowledge):
    started = start()
    ask(started, "How long do returns take?")

    assert all(m["agent"] is None for m in messages(started))


# ---------------------------------------------------------------------
# Polling with ?after=
# ---------------------------------------------------------------------
def test_after_gives_only_newer_messages(core):
    started = start()
    first = event(started, "waiting").json()
    time.sleep(0.01)
    agent_message(started, "Hello, I'm here.")

    newer = messages(started, after=first["created_at"].replace("+", "%2B"))

    assert [m["content"] for m in newer] == ["Hello, I'm here."]


def test_a_bad_after_is_400(core):
    started = start()
    url = f"/v1/chat/conversations/{started['conversation']['id']}/messages?after=yesterday"

    response = widget().get(url, HTTP_X_CONVERSATION_TOKEN=started["conversation_token"])

    assert response.status_code == 400


def test_dashboard_polls_are_not_audited_again(core, monkeypatch):
    sent = []
    monkeypatch.setattr("conversations.views._audit_view", lambda *args: sent.append(args))
    started = start()
    url = f"/v1/chat/conversations/{started['conversation']['id']}/messages"

    dashboard().get(url)
    dashboard().get(f"{url}?after=2026-01-01T00:00:00Z")

    assert len(sent) == 1


# ---------------------------------------------------------------------
# Decision 0033 update: the Handoff inbox reads the chats handed over, nothing else
# ---------------------------------------------------------------------
def admin_with(permissions):
    from platform_common.user_token import create_access_token

    client = APIClient()
    token = create_access_token(chat.USER, TENANT, "admin", permissions=permissions)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


INBOX = ["handoff.view", "handoff.reply", "handoff.specialist"]  # an Admin specialist


def test_an_admin_specialist_reads_a_chat_that_was_handed_over(core, model, knowledge):
    started = start()
    ask(started, "I want a refund")
    assert event(started, "assigned", agent=AGENT).status_code == 201
    url = f"/v1/chat/conversations/{started['conversation']['id']}/messages"

    response = admin_with(INBOX).get(url)

    assert response.status_code == 200, response.content
    assert any(item["role"] == "user" for item in response.json()["items"])
    # still readable after the person left (resolved tickets stay in the inbox)
    event(started, "resolved", agent=AGENT)
    assert admin_with(INBOX).get(url).status_code == 200


def test_the_handoff_inbox_does_not_open_other_chats(core, model, knowledge):
    started = start()
    ask(started, "What are your opening hours?")  # never handed over
    url = f"/v1/chat/conversations/{started['conversation']['id']}/messages"

    assert admin_with(INBOX).get(url).status_code == 403
    assert admin_with(INBOX).get("/v1/chat/conversations").status_code == 403  # no list
    assert admin_with(["knowledge.view"]).get(url).status_code == 403


# ---------------------------------------------------------------------
# Polling from the browser: no Origin on a GET to the same site (live test, 2026-12-29)
# ---------------------------------------------------------------------
def poll(started, **headers):
    client = APIClient()
    client.credentials(HTTP_X_PUBLISHABLE_KEY=chat.PK, **headers)
    return client.get(
        f"/v1/chat/conversations/{started['conversation']['id']}/messages?after=2026-01-01T00:00:00Z",
        HTTP_X_CONVERSATION_TOKEN=started["conversation_token"],
    )


def test_a_poll_without_origin_uses_the_pages_address(core):
    started = start()

    response = poll(started, HTTP_REFERER="https://www.acme.in/c/pk_x?embed=1")

    assert response.status_code == 200, response.content
    assert core.checked[-1][2] == "https://www.acme.in"


def test_a_poll_from_a_page_of_another_website_is_refused(core):
    started = start()

    assert poll(started, HTTP_REFERER="https://evil.example/page").status_code == 403


def test_a_poll_without_origin_and_referer_is_refused(core):
    started = start()

    assert poll(started).status_code == 403


def test_the_origin_header_still_wins(core):
    started = start()

    response = poll(started, HTTP_ORIGIN="https://evil.example", HTTP_REFERER=chat.ORIGIN + "/x")

    assert response.status_code == 403


@pytest.mark.parametrize(
    "referer, website",
    [
        ("https://shop.example:8443/page?x=1", "https://shop.example:8443"),
        ("https://user:pw@shop.example/page", "https://shop.example"),
        ("javascript:alert(1)", None),
        ("not a url", None),
    ],
)
def test_the_website_from_the_referer(referer, website):
    from django.test import RequestFactory

    from conversations.clients import website_of

    assert website_of(RequestFactory().get("/", HTTP_REFERER=referer)) == website
