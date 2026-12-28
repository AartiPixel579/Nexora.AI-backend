"""Decision 0035: chat-service hands a question over to a person - no answer in the
knowledge, the visitor asks for a person, or a sensitive topic - and "Talk to the team".
core-service and the AI model are faked; the database and the privacy layers are real."""

from __future__ import annotations

import dataclasses
import json
import uuid

import pytest

from conversations import answer as answers
from conversations import core_client, handoff
from conversations.answer import ModelAnswer
from conversations.models import Conversation, Message
from platform_common.tenancy.db import tenant_transaction
from retrieval.search import RetrievalResult
from tests import test_chat_api as chat
from tests.test_chat_api import TENANT, ask, server, start, widget

pytestmark = pytest.mark.django_db(transaction=True)

core, knowledge = chat.core, chat.knowledge

GENERAL = core_client.QueryType(uuid.uuid4(), "General", "Anything else", "", True)
BILLING = core_client.QueryType(
    uuid.uuid4(), "Billing", "Invoices, refunds and payments", "Where is my refund?", False
)
TICKET = uuid.uuid4()


class FakeModel:
    """Answers, small-talk checks and the sorting call, told apart by their rules."""

    def __init__(self):
        self.reply = "You can return items within 30 days."
        self.small_talk = answers.NO_ANSWER
        self.sorted = json.dumps({"query_type": "Billing", "summary": "Wants a refund."})
        self.sort_calls: list[tuple[str, str]] = []
        self.fail_sorting = False
        self.systems: list[str] = []

    def __call__(self, system, content):
        self.systems.append(system)
        if system == answers.REWRITE_RULES:
            text = content.rsplit("Customer's last message:\n", 1)[1]
        elif system.startswith("You sort"):
            self.sort_calls.append((system, content))
            if self.fail_sorting:
                raise answers.AnswerUnavailable("down")
            text = self.sorted
        elif "You have NO information" in system:
            text = self.small_talk
        else:
            text = self.reply
        return ModelAnswer(text=text, input_tokens=10, output_tokens=5, model="fake-model")


class FakeTickets:
    """core's query types and tickets."""

    def __init__(self):
        self.types = [GENERAL, BILLING]
        self.assignee: str | None = "Priya"
        self.opened: list[dict] = []
        self.summaries: list[tuple] = []
        self.down = False

    def query_types(self, tenant_id):
        if self.down:
            raise core_client.CoreUnavailable("down")
        return self.types

    def open_ticket(self, tenant_id, conversation_id, *, reason, query_type_id, question):
        self.opened.append(
            {
                "conversation_id": conversation_id,
                "reason": reason,
                "query_type_id": query_type_id,
                "question": question,
            }
        )
        chosen = next((t for t in self.types if t.id == query_type_id), GENERAL)
        return core_client.OpenedTicket(TICKET, self.assignee, chosen.name)

    def add_summary(self, tenant_id, ticket_id, summary):
        self.summaries.append((ticket_id, summary))


@pytest.fixture
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(answers, "GeminiAnswerer", lambda: fake)
    return fake


@pytest.fixture
def tickets(monkeypatch, core):
    fake = FakeTickets()
    monkeypatch.setattr(core_client, "query_types", fake.query_types)
    monkeypatch.setattr(core_client, "open_ticket", fake.open_ticket)
    monkeypatch.setattr(core_client, "add_summary", fake.add_summary)
    basics = core.tenant_basics
    core.human_handoff = True
    monkeypatch.setattr(
        core_client,
        "tenant_basics",
        lambda tenant_id: dataclasses.replace(basics(tenant_id), human_handoff=core.human_handoff),
    )
    return fake


def nothing_found(knowledge):
    knowledge.result = RetrievalResult(relevant=False, chunks=[], best_similarity=0.1)


def conversation(started) -> Conversation:
    with tenant_transaction(TENANT):
        return Conversation.objects.get(id=started["conversation"]["id"])


def contents(started) -> list[tuple[str, str]]:
    with tenant_transaction(TENANT):
        return list(
            Message.objects.filter(conversation_id=started["conversation"]["id"])
            .order_by("created_at")
            .values_list("role", "content")
        )


# ---------------------------------------------------------------------
# When it hands over
# ---------------------------------------------------------------------
def test_no_answer_in_the_knowledge_goes_to_an_available_specialist(
    core, model, knowledge, tickets
):
    nothing_found(knowledge)
    started = start()

    response = ask(started, "Where is my refund for order 7?")

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["escalated"] is True
    assert body["answer"]["content"] == (
        "I'm connecting you with our Billing team. Please stay in this chat."
    )
    assert body["answer"]["sources"] == []
    assert contents(started)[-1] == ("system", "Priya has joined the chat.")
    assert conversation(started).status == "handed_off"
    assert conversation(started).ticket_id == TICKET
    assert tickets.opened == [
        {
            "conversation_id": uuid.UUID(started["conversation"]["id"]),
            "reason": "no_good_answer",
            "query_type_id": BILLING.id,
            "question": "Where is my refund for order 7?",
        }
    ]
    assert tickets.summaries == [(TICKET, "Wants a refund.")]


def test_nobody_available_the_team_is_busy(core, model, knowledge, tickets):
    nothing_found(knowledge)
    tickets.assignee = None
    started = start()

    ask(started, "Where is my refund?")

    assert contents(started)[-1] == (
        "system",
        "Our Billing team is busy right now. Please stay here; someone will reply in this chat.",
    )
    assert conversation(started).status == "handed_off"


def test_the_answer_model_marks_a_request_for_a_person(core, model, knowledge, tickets):
    model.reply = "Of course.\n[[HANDOFF:person]]"
    started = start()

    body = ask(started, "Can I talk to a human about returns?").json()

    assert body["escalated"] is True
    assert tickets.opened[0]["reason"] == "user_requested"
    assert "[[" not in body["answer"]["content"]


def test_the_answer_model_marks_a_sensitive_topic(core, model, knowledge, tickets):
    model.reply = "Returns take 30 days. [[HANDOFF:sensitive]]"
    started = start()

    ask(started, "I want my money back, this is a scam!")

    assert tickets.opened[0]["reason"] == "sensitive_topic"


def test_the_answer_model_says_the_passages_do_not_answer(core, model, knowledge, tickets):
    model.reply = "Sorry, I don't know that. [[HANDOFF:no_answer]]"
    started = start()

    body = ask(started, "Do you ship to Mars?").json()

    assert body["escalated"] is True
    assert tickets.opened[0]["reason"] == "no_good_answer"


def test_a_request_for_a_person_without_knowledge(core, model, knowledge, tickets):
    nothing_found(knowledge)
    model.small_talk = "[[HANDOFF:person]]"
    started = start()

    ask(started, "Please let me talk to someone")

    assert tickets.opened[0]["reason"] == "user_requested"


def test_small_talk_is_not_handed_over(core, model, knowledge, tickets):
    nothing_found(knowledge)
    model.small_talk = "Hi! How can I help with Acme?"
    started = start()

    body = ask(started, "how is your day going").json()

    assert body["escalated"] is False
    assert tickets.opened == []


def test_a_good_answer_is_not_handed_over(core, model, knowledge, tickets):
    started = start()

    body = ask(started, "How long do returns take?").json()

    assert body["escalated"] is False
    assert body["answer"]["content"] == "You can return items within 30 days."
    assert tickets.opened == []
    assert model.sort_calls == []


def test_the_hand_over_rules_are_only_asked_while_it_is_on(core, model, knowledge, tickets):
    core.human_handoff = False
    started = start()
    ask(started, "How long do returns take?")
    nothing_found(knowledge)

    body = ask(started, "Where is my refund?").json()

    assert body["escalated"] is False
    assert body["answer"]["content"] == answers.dont_know("en")
    assert tickets.opened == []
    assert not any("HANDOFF" in system for system in model.systems)


def test_while_handed_off_the_next_message_waits_for_the_person(core, model, knowledge, tickets):
    nothing_found(knowledge)
    started = start()
    ask(started, "Where is my refund?")

    response = ask(started, "Hello? Anyone?")

    assert response.status_code == 202
    assert len(tickets.opened) == 1


# ---------------------------------------------------------------------
# Sorting and the visitor's language
# ---------------------------------------------------------------------
def test_an_unknown_type_name_goes_to_general(core, model, knowledge, tickets):
    nothing_found(knowledge)
    model.sorted = json.dumps({"query_type": "Astronauts", "summary": "Asks about Mars."})
    started = start()

    body = ask(started, "Do you ship to Mars?").json()

    assert tickets.opened[0]["query_type_id"] == GENERAL.id
    assert body["answer"]["content"] == (
        "I'm connecting you with our team. Please stay in this chat."
    )


def test_if_sorting_fails_it_still_hands_over_to_general(core, model, knowledge, tickets):
    nothing_found(knowledge)
    model.fail_sorting = True
    started = start()

    body = ask(started, "Where is my refund?").json()

    assert body["escalated"] is True
    assert tickets.opened[0]["query_type_id"] == GENERAL.id
    assert tickets.summaries == []


def test_messy_json_from_the_model_is_read(core, model, knowledge, tickets):
    nothing_found(knowledge)
    model.sorted = '```json\n{"query_type": "billing", "summary": "Refund."}\n```'
    started = start()

    ask(started, "Where is my refund?")

    assert tickets.opened[0]["query_type_id"] == BILLING.id


def test_the_sorting_call_sees_the_types(core, model, knowledge, tickets):
    nothing_found(knowledge)
    started = start()

    ask(started, "Where is my refund?")

    system, content = model.sort_calls[0]
    assert '"Billing": Invoices, refunds and payments (e.g. "Where is my refund?")' in content
    assert 'choose "General"' in system
    assert "the company's knowledge has no answer" in system


def test_personal_data_is_masked_before_sorting_and_in_the_ticket(core, model, knowledge, tickets):
    nothing_found(knowledge)
    started = start()

    ask(started, "My email is ravi.kumar@example.com, where is my refund?")

    assert "ravi.kumar@example.com" not in model.sort_calls[0][1]
    assert "ravi.kumar@example.com" not in tickets.opened[0]["question"]


def test_texts_follow_the_visitors_language(core, model, knowledge, tickets):
    nothing_found(knowledge)
    core.languages = ["en", "hi", "de"]
    started = start()

    body = ask(started, "Wo ist meine Rückerstattung? Ich habe nicht bezahlt.").json()

    assert body["answer"]["content"] == (
        "Ich verbinde dich mit unserem Billing-Team. Bitte bleib in diesem Chat."
    )
    assert contents(started)[-1] == ("system", "Priya ist dem Chat beigetreten.")


def test_if_core_cannot_open_the_ticket_the_visitor_gets_the_usual_answer(
    core, model, knowledge, tickets
):
    nothing_found(knowledge)
    tickets.down = True
    started = start()

    body = ask(started, "Where is my refund?").json()

    assert body["escalated"] is False
    assert body["answer"]["content"] == answers.dont_know("en")
    assert conversation(started).status == "active"


def test_the_sorting_tokens_are_counted(core, model, knowledge, tickets):
    nothing_found(knowledge)
    started = start()

    ask(started, "Where is my refund?")

    tokens = [e for e in core.usage[-1] if e["type"] == "llm_tokens"][0]
    assert tokens["metadata"]["input"] == 20  # small-talk check + sorting
    assert any(e["type"] == "unanswered_question" for e in core.usage[-1])


# ---------------------------------------------------------------------
# "Talk to the team"
# ---------------------------------------------------------------------
def handoff_call(started, body=None, client=None):
    return (client or widget()).post(
        f"/v1/chat/conversations/{started['conversation']['id']}/handoff",
        body or {},
        format="json",
        HTTP_X_CONVERSATION_TOKEN=started["conversation_token"],
    )


def test_talk_to_the_team_hands_over_the_last_question(core, model, knowledge, tickets):
    started = start()
    ask(started, "How long do returns take?")

    response = handoff_call(started)

    assert response.status_code == 200, response.content
    assert response.json()["ticket_id"] == str(TICKET)
    assert response.json()["conversation"]["status"] == "handed_off"
    assert response.json()["conversation"]["ticket_id"] == str(TICKET)
    assert tickets.opened[0]["reason"] == "user_requested"
    assert tickets.opened[0]["question"] == "How long do returns take?"
    assert contents(started)[-2:] == [
        ("assistant", "I'm connecting you with our Billing team. Please stay in this chat."),
        ("system", "Priya has joined the chat."),
    ]


def test_talk_to_the_team_with_a_note(core, model, knowledge, tickets):
    started = start()

    handoff_call(started, {"note": "Call me at 98765 43210 about my invoice"})

    assert "98765 43210" not in tickets.opened[0]["question"]
    assert contents(started)[0][0] == "user"


def test_talk_to_the_team_twice_gives_the_same_ticket(core, model, knowledge, tickets):
    started = start()
    first = handoff_call(started)

    second = handoff_call(started)

    assert second.status_code == 200
    assert second.json()["ticket_id"] == first.json()["ticket_id"]
    assert len(tickets.opened) == 1


def test_talk_to_the_team_is_409_while_it_is_off(core, model, knowledge, tickets):
    core.human_handoff = False

    assert handoff_call(start()).status_code == 409


def test_talk_to_the_team_needs_the_conversation_token(core, model, knowledge, tickets):
    started = start()
    other = start()

    response = widget().post(
        f"/v1/chat/conversations/{started['conversation']['id']}/handoff",
        {},
        format="json",
        HTTP_X_CONVERSATION_TOKEN=other["conversation_token"],
    )

    assert response.status_code == 401


def test_a_server_may_ask_for_a_person_too(core, model, knowledge, tickets):
    started = start(server())

    response = server().post(
        f"/v1/chat/conversations/{started['conversation']['id']}/handoff", {}, format="json"
    )

    assert response.status_code == 200, response.content


def test_talk_to_the_team_when_core_is_down_is_503(core, model, knowledge, tickets):
    tickets.down = True

    response = handoff_call(start())

    assert response.status_code == 503


# ---------------------------------------------------------------------
# The mark
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "text, reason",
    [
        ("Sure.\n[[HANDOFF:person]]", "user_requested"),
        ("[[ handoff : Sensitive ]]", "sensitive_topic"),
        ("No idea [[HANDOFF:no_answer]]", "no_good_answer"),
        ("Returns take 30 days.", None),
    ],
)
def test_the_mark_is_read_and_removed(text, reason):
    clean, found = handoff.marked(text)

    assert found == reason
    assert "[[" not in clean
