"""B22 Tickets API (human handoff) - "Done when": the full ticket life cycle works,
with role checks. Contract: docs/openapi/core.yaml (Tickets)."""

import json
import uuid

import httpx
import pytest
from django.db import IntegrityError

from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_query_type, make_ticket, reload_ticket
from tickets.models import Ticket, TicketEvent

pytestmark = pytest.mark.django_db


def events_of(ticket):
    with tenant_transaction(ticket.tenant_id):
        return list(TicketEvent.objects.filter(ticket_id=ticket.id).order_by("created_at", "id"))


def error_code(response):
    return response.json()["error"]["code"]


# ---------------------------------------------------------------------
# The whole life cycle
# ---------------------------------------------------------------------
def test_full_life_cycle_open_assign_reply_resolve_reopen(
    tenant_a, login_as, chat_service_as, fake_chat
):
    conversation = uuid.uuid4()
    agent = tenant_a.agent
    billing = make_query_type(tenant_a, specialists=[agent])  # not available: it waits

    # chat-service escalates
    created = chat_service_as(tenant_a).post(
        "/internal/v1/tickets",
        {
            "conversation_id": str(conversation),
            "reason": "no_good_answer",
            "priority": "high",
            "query_type_id": str(billing.id),
            "question": "Where is my refund?",
        },
        format="json",
    )
    assert created.status_code == 201, created.content
    ticket_id = created.json()["id"]
    assert created.json()["status"] == "open"
    assert created.json()["assignee"] is None

    # B24 adds the AI summary and suggested reply
    suggestion = chat_service_as(tenant_a).put(
        f"/internal/v1/tickets/{ticket_id}/suggestion",
        {"summary": "Wants a refund.", "suggested_reply": "Sorry! Your refund is on its way."},
        format="json",
    )
    assert suggestion.status_code == 200

    # The agent takes it
    client = login_as(agent)
    assigned = client.post(
        f"/v1/tickets/{ticket_id}/assign", {"assignee_id": str(agent.id)}, format="json"
    )
    assert assigned.status_code == 200, assigned.content
    assert assigned.json()["status"] == "assigned"
    assert assigned.json()["assignee"] == {"id": str(agent.id), "name": agent.name}

    # ... sends the (edited) suggestion
    reply = client.post(
        f"/v1/tickets/{ticket_id}/replies",
        {"message": "Sorry! Your refund is on its way today.", "used_suggestion": True},
        format="json",
    )
    assert reply.status_code == 201, reply.content
    assert reply.json()["type"] == "reply_sent"
    assert reply.json()["data"] == {
        "message": "Sorry! Your refund is on its way today.",
        "used_suggestion": True,
    }
    assert len(fake_chat.requests) == 1

    # ... resolves it
    resolved = client.post(
        f"/v1/tickets/{ticket_id}/resolve",
        {"note": "Refund done", "offer_as_knowledge": True, "case_specific": False},
        format="json",
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolved_at"] is not None

    # ... and reopens it
    reopened = client.post(f"/v1/tickets/{ticket_id}/reopen", {"reason": "User wrote again"})
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "assigned"
    assert reopened.json()["resolved_at"] is None

    # Every step is in the history, in order, with who did it
    history = client.get(f"/v1/tickets/{ticket_id}/events")
    assert history.status_code == 200
    items = history.json()["items"]
    assert [event["type"] for event in items] == [
        "created",
        "suggestion_added",
        "assigned",
        "reply_sent",
        "resolved",
        "reopened",
    ]
    assert items[0]["actor"] == {"type": "service", "id": None, "name": "chat-service"}
    assert items[2]["actor"] == {"type": "user", "id": str(agent.id), "name": agent.name}
    assert items[2]["data"] == {"assignee_id": str(agent.id), "automatic": False}
    assert items[4]["data"] == {
        "note": "Refund done",
        "offer_as_knowledge": True,
        "case_specific": False,
    }
    assert items[5]["data"] == {"reason": "User wrote again"}
    assert history.json()["total"] == 6

    detail = client.get(f"/v1/tickets/{ticket_id}").json()
    assert detail["summary"] == "Wants a refund."
    assert detail["suggested_reply"] == "Sorry! Your refund is on its way."
    assert detail["reason"] == "no_good_answer"
    assert detail["priority"] == "high"


# ---------------------------------------------------------------------
# List and filters
# ---------------------------------------------------------------------
def test_list_newest_first_with_filters(tenant_a, login_as):
    agent = tenant_a.agent
    old = make_ticket(tenant_a)
    mine = make_ticket(tenant_a, assignee=agent, priority="high")
    done = make_ticket(tenant_a, status="resolved")
    client = login_as(tenant_a.users["viewer"])

    everything = client.get("/v1/tickets").json()
    assert [t["id"] for t in everything["items"]] == [str(done.id), str(mine.id), str(old.id)]
    assert everything["total"] == 3

    def ids(query):
        return [t["id"] for t in client.get(f"/v1/tickets?{query}").json()["items"]]

    assert ids("status=open") == [str(old.id)]
    assert ids(f"assignee_id={agent.id}") == [str(mine.id)]
    assert ids("priority=high") == [str(mine.id)]
    assert ids("status=resolved") == [str(done.id)]


def test_list_has_pages(tenant_a, login_as):
    for _ in range(3):
        make_ticket(tenant_a)
    body = login_as(tenant_a.owner).get("/v1/tickets?page=2&page_size=2").json()
    assert body["page"] == 2
    assert body["total"] == 3
    assert len(body["items"]) == 1


def test_list_refuses_a_wrong_filter(tenant_a, login_as):
    response = login_as(tenant_a.owner).get("/v1/tickets?status=closed")
    assert response.status_code == 400
    assert error_code(response) == "validation_error"


# ---------------------------------------------------------------------
# Assign
# ---------------------------------------------------------------------
def test_an_admin_assigns_to_any_agent_and_unassigns(tenant_a, login_as):
    ticket = make_ticket(tenant_a)
    client = login_as(tenant_a.users["admin"])

    assigned = client.post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(tenant_a.agent.id)}, format="json"
    )
    assert assigned.json()["status"] == "assigned"

    unassigned = client.post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": None}, format="json"
    )
    assert unassigned.status_code == 200
    assert unassigned.json()["status"] == "open"
    assert unassigned.json()["assignee"] is None
    assert [e.type for e in events_of(ticket)] == ["assigned", "unassigned"]


def test_an_agent_may_only_assign_to_themselves(tenant_a, login_as):
    ticket = make_ticket(tenant_a)
    client = login_as(tenant_a.agent)

    to_admin = client.post(
        f"/v1/tickets/{ticket.id}/assign",
        {"assignee_id": str(tenant_a.users["admin"].id)},
        format="json",
    )
    assert to_admin.status_code == 403

    to_self = client.post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(tenant_a.agent.id)}, format="json"
    )
    assert to_self.status_code == 200


def test_an_agent_cannot_take_or_drop_someone_elses_ticket(tenant_a, login_as):
    ticket = make_ticket(tenant_a, assignee=tenant_a.users["admin"])
    client = login_as(tenant_a.agent)

    take = client.post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(tenant_a.agent.id)}, format="json"
    )
    drop = client.post(f"/v1/tickets/{ticket.id}/assign", {"assignee_id": None}, format="json")

    assert take.status_code == 403
    assert drop.status_code == 403
    assert reload_ticket(ticket).assignee_id == tenant_a.users["admin"].id


def test_assigning_the_same_person_again_records_nothing(tenant_a, login_as):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    response = login_as(tenant_a.owner).post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(tenant_a.agent.id)}, format="json"
    )
    assert response.status_code == 200
    assert events_of(ticket) == []


@pytest.mark.parametrize("role", ["viewer", "knowledge_editor"])
def test_only_owners_admins_and_agents_can_be_assigned(tenant_a, login_as, role):
    ticket = make_ticket(tenant_a)
    response = login_as(tenant_a.owner).post(
        f"/v1/tickets/{ticket.id}/assign",
        {"assignee_id": str(tenant_a.users[role].id)},
        format="json",
    )
    assert response.status_code == 400
    assert "assignee_id" in response.json()["error"]["details"]


def test_an_inactive_or_unknown_user_cannot_be_assigned(tenant_a, login_as):
    ticket = make_ticket(tenant_a)
    with tenant_transaction(tenant_a.tenant.id):
        tenant_a.agent.is_active = False
        tenant_a.agent.save(update_fields=["is_active"])
    client = login_as(tenant_a.owner)

    for assignee in (tenant_a.agent.id, uuid.uuid4()):
        response = client.post(
            f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(assignee)}, format="json"
        )
        assert response.status_code == 400


def test_assignee_id_is_required_but_may_be_null(tenant_a, login_as):
    ticket = make_ticket(tenant_a)
    response = login_as(tenant_a.owner).post(f"/v1/tickets/{ticket.id}/assign", {}, format="json")
    assert response.status_code == 400


# ---------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------
def test_reply_is_delivered_to_chat_service_with_a_service_token(tenant_a, login_as, fake_chat):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/replies",
        {"message": "  Your order ships today.  ", "used_suggestion": False},
        format="json",
    )

    assert response.status_code == 201
    [sent] = fake_chat.requests
    assert sent.method == "POST"
    assert str(sent.url) == (
        f"http://chat.test:8002/internal/v1/conversations/{ticket.conversation_id}/agent-messages"
    )
    assert sent.headers["X-Service-Token"]
    assert json.loads(sent.content) == {
        "message": "Your order ships today.",
        "ticket_id": str(ticket.id),
        "agent": {"id": str(tenant_a.agent.id), "name": tenant_a.agent.name},
    }


def test_the_user_gets_the_real_text_the_history_keeps_it_protected(tenant_a, login_as, fake_chat):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    message = "We will call you on 98765 43210 about it."

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/replies",
        {"message": message, "used_suggestion": False},
        format="json",
    )

    assert json.loads(fake_chat.requests[0].content)["message"] == message  # the real text
    stored = events_of(ticket)[0].data["message"]
    assert "98765 43210" not in stored
    assert "<PHONE_NUMBER_1>" in stored
    assert response.json()["data"]["message"] == stored


@pytest.mark.parametrize("answer", [503, 500, 400, httpx.ConnectError("connection refused")])
def test_reply_is_not_recorded_when_chat_service_fails(tenant_a, login_as, fake_chat, answer):
    fake_chat.answer = answer
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/replies", {"message": "Hello", "used_suggestion": False}
    )

    assert response.status_code == 503
    assert error_code(response) == "service_unavailable"
    assert events_of(ticket) == []


@pytest.mark.parametrize("answer", [404, 409])
def test_reply_to_a_conversation_that_cannot_receive_it_is_a_conflict(
    tenant_a, login_as, fake_chat, answer
):
    fake_chat.answer = answer
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/replies", {"message": "Hello", "used_suggestion": False}
    )

    assert response.status_code == 409
    assert events_of(ticket) == []


def test_log_mode_records_the_reply_without_calling_chat_service(tenant_a, login_as, caplog):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    with caplog.at_level("INFO", logger="tickets.delivery"):
        response = login_as(tenant_a.agent).post(
            f"/v1/tickets/{ticket.id}/replies",
            {"message": "Secret text 98765 43210", "used_suggestion": False},
        )
    assert response.status_code == 201
    assert "NOT delivered" in caplog.text
    assert "Secret text" not in caplog.text  # the reply itself is never logged


def test_an_agent_cannot_reply_to_a_ticket_that_is_not_theirs(tenant_a, login_as, fake_chat):
    unassigned = make_ticket(tenant_a)
    someone_elses = make_ticket(tenant_a, assignee=tenant_a.users["admin"])

    for ticket in (unassigned, someone_elses):
        response = login_as(tenant_a.agent).post(
            f"/v1/tickets/{ticket.id}/replies", {"message": "Hi", "used_suggestion": False}
        )
        assert response.status_code == 403
    assert fake_chat.requests == []


def test_owners_and_admins_may_reply_to_any_ticket(tenant_a, login_as):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    for role in ("owner", "admin"):
        response = login_as(tenant_a.users[role]).post(
            f"/v1/tickets/{ticket.id}/replies", {"message": "Hi", "used_suggestion": False}
        )
        assert response.status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        {"message": "", "used_suggestion": False},
        {"message": "x" * 4001, "used_suggestion": False},
        {"message": "Hi"},
    ],
)
def test_reply_body_is_checked(tenant_a, login_as, body):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/replies", body, format="json"
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------
# Resolved tickets (409) and reopen
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "action, body",
    [
        ("assign", {"assignee_id": None}),
        ("replies", {"message": "Hi", "used_suggestion": False}),
        ("resolve", {}),
    ],
)
def test_a_resolved_ticket_cannot_be_changed(tenant_a, login_as, action, body):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent, status="resolved")
    response = login_as(tenant_a.owner).post(
        f"/v1/tickets/{ticket.id}/{action}", body, format="json"
    )
    assert response.status_code == 409
    assert error_code(response) == "conflict"


def test_only_a_resolved_ticket_can_be_reopened(tenant_a, login_as):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    response = login_as(tenant_a.owner).post(f"/v1/tickets/{ticket.id}/reopen")
    assert response.status_code == 409


def test_reopen_without_assignee_makes_it_open(tenant_a, login_as):
    ticket = make_ticket(tenant_a, status="resolved")
    response = login_as(tenant_a.owner).post(f"/v1/tickets/{ticket.id}/reopen")
    assert response.status_code == 200
    assert response.json()["status"] == "open"
    assert events_of(ticket)[0].data == {"reason": None}


def test_reopen_is_refused_while_the_conversation_has_a_newer_open_ticket(tenant_a, login_as):
    conversation = uuid.uuid4()
    old = make_ticket(tenant_a, conversation_id=conversation, status="resolved")
    make_ticket(tenant_a, conversation_id=conversation)

    response = login_as(tenant_a.owner).post(f"/v1/tickets/{old.id}/reopen")

    assert response.status_code == 409
    assert reload_ticket(old).status == "resolved"
    assert events_of(old) == []


def test_an_agent_can_only_resolve_and_reopen_their_own_tickets(tenant_a, login_as):
    open_one = make_ticket(tenant_a, assignee=tenant_a.users["admin"])
    resolved_one = make_ticket(tenant_a, assignee=tenant_a.users["admin"], status="resolved")
    client = login_as(tenant_a.agent)

    assert client.post(f"/v1/tickets/{open_one.id}/resolve").status_code == 403
    assert client.post(f"/v1/tickets/{resolved_one.id}/reopen").status_code == 403


def test_resolve_keeps_the_knowledge_flags_and_protects_the_note(tenant_a, login_as):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/resolve",
        {"note": "Called him on 98765 43210", "offer_as_knowledge": True, "case_specific": True},
        format="json",
    )
    assert response.status_code == 200
    data = events_of(ticket)[0].data
    assert data["offer_as_knowledge"] is True
    assert data["case_specific"] is True
    assert "98765 43210" not in data["note"]


def test_resolve_defaults(tenant_a, login_as):
    ticket = make_ticket(tenant_a, assignee=tenant_a.agent)
    login_as(tenant_a.agent).post(f"/v1/tickets/{ticket.id}/resolve")
    assert events_of(ticket)[0].data == {
        "note": None,
        "offer_as_knowledge": False,
        "case_specific": False,
    }


# ---------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "method, path, body",
    [
        ("get", "", None),
        ("get", "/events", None),
        ("post", "/assign", {"assignee_id": None}),
        ("post", "/replies", {"message": "Hi", "used_suggestion": False}),
        ("post", "/resolve", {}),
        ("post", "/reopen", {}),
    ],
)
def test_another_companys_ticket_is_not_found(tenant_a, tenant_b, login_as, method, path, body):
    theirs = make_ticket(tenant_b, assignee=tenant_b.agent)
    response = getattr(login_as(tenant_a.owner), method)(
        f"/v1/tickets/{theirs.id}{path}", body, format="json"
    )
    assert response.status_code == 404
    assert reload_ticket(theirs).status == "assigned"


def test_the_list_shows_only_this_companys_tickets(tenant_a, tenant_b, login_as):
    mine = make_ticket(tenant_a)
    make_ticket(tenant_b)
    items = login_as(tenant_a.owner).get("/v1/tickets").json()["items"]
    assert [t["id"] for t in items] == [str(mine.id)]


def test_an_agent_of_another_company_cannot_be_assigned(tenant_a, tenant_b, login_as):
    ticket = make_ticket(tenant_a)
    response = login_as(tenant_a.owner).post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(tenant_b.agent.id)}, format="json"
    )
    assert response.status_code == 400
    assert reload_ticket(ticket).assignee_id is None


def test_database_allows_only_one_unresolved_ticket_per_conversation(tenant_a):
    conversation = uuid.uuid4()
    make_ticket(tenant_a, conversation_id=conversation)
    with pytest.raises(IntegrityError):
        make_ticket(tenant_a, conversation_id=conversation)
    # ... but a resolved one plus a new one is fine
    make_ticket(tenant_a, conversation_id=uuid.uuid4(), status=Ticket.Status.RESOLVED)
