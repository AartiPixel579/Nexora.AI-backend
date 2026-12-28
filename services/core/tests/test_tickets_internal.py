"""B22 internal endpoints for chat-service (escalation B23, AI suggestion B24)."""

import uuid

import pytest

from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_ticket, reload_ticket
from tickets.models import Ticket

pytestmark = pytest.mark.django_db


def count_tickets(tenant):
    with tenant_transaction(tenant.tenant.id):
        return Ticket.objects.count()


def test_the_same_conversation_twice_gives_one_ticket(tenant_a, chat_service_as):
    client = chat_service_as(tenant_a)
    body = {"conversation_id": str(uuid.uuid4()), "reason": "user_requested"}

    first = client.post("/internal/v1/tickets", body, format="json")
    second = client.post(
        "/internal/v1/tickets", {**body, "reason": "repeated_failures"}, format="json"
    )

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["reason"] == "user_requested"  # the first rule's reason stays
    assert count_tickets(tenant_a) == 1


def test_priority_defaults_to_normal(tenant_a, chat_service_as):
    response = chat_service_as(tenant_a).post(
        "/internal/v1/tickets",
        {"conversation_id": str(uuid.uuid4()), "reason": "sensitive_topic"},
        format="json",
    )
    assert response.json()["priority"] == "normal"


def test_a_resolved_conversation_gets_a_new_ticket_when_escalated_again(tenant_a, chat_service_as):
    conversation = uuid.uuid4()
    old = make_ticket(tenant_a, conversation_id=conversation, status="resolved")

    response = chat_service_as(tenant_a).post(
        "/internal/v1/tickets",
        {"conversation_id": str(conversation), "reason": "no_good_answer"},
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["id"] != str(old.id)


@pytest.mark.parametrize(
    "body",
    [
        {"reason": "user_requested"},
        {"conversation_id": "not-a-uuid", "reason": "user_requested"},
        {"conversation_id": str(uuid.uuid4()), "reason": "bored"},
        {"conversation_id": str(uuid.uuid4()), "reason": "user_requested", "priority": "urgent"},
    ],
)
def test_create_checks_the_body(tenant_a, chat_service_as, body):
    response = chat_service_as(tenant_a).post("/internal/v1/tickets", body, format="json")
    assert response.status_code == 400


def test_tickets_are_created_for_the_tenant_in_the_token(tenant_a, tenant_b, chat_service_as):
    chat_service_as(tenant_b).post(
        "/internal/v1/tickets",
        {"conversation_id": str(uuid.uuid4()), "reason": "user_requested"},
        format="json",
    )
    assert count_tickets(tenant_a) == 0
    assert count_tickets(tenant_b) == 1


def test_suggestion_is_stored_and_recorded(tenant_a, chat_service_as, login_as):
    ticket = make_ticket(tenant_a)
    response = chat_service_as(tenant_a).put(
        f"/internal/v1/tickets/{ticket.id}/suggestion",
        {"summary": "Asks about delivery.", "suggested_reply": "It arrives tomorrow."},
        format="json",
    )
    assert response.status_code == 200
    assert response.json()["suggested_reply"] == "It arrives tomorrow."
    events = login_as(tenant_a.owner).get(f"/v1/tickets/{ticket.id}/events").json()["items"]
    assert [e["type"] for e in events] == ["suggestion_added"]


def test_a_summary_alone_is_enough(tenant_a, chat_service_as):
    # Decision 0035: chat-service sends only Mira's summary
    ticket = make_ticket(tenant_a)
    response = chat_service_as(tenant_a).put(
        f"/internal/v1/tickets/{ticket.id}/suggestion", {"summary": "Only this"}, format="json"
    )
    assert response.status_code == 200, response.content
    assert response.json()["summary"] == "Only this"
    assert response.json()["suggested_reply"] is None


def test_the_summary_is_needed(tenant_a, chat_service_as):
    ticket = make_ticket(tenant_a)
    response = chat_service_as(tenant_a).put(
        f"/internal/v1/tickets/{ticket.id}/suggestion", {"suggested_reply": "Hi"}, format="json"
    )
    assert response.status_code == 400


def test_suggestion_for_another_companys_ticket_is_not_found(tenant_a, tenant_b, chat_service_as):
    theirs = make_ticket(tenant_b)
    response = chat_service_as(tenant_a).put(
        f"/internal/v1/tickets/{theirs.id}/suggestion",
        {"summary": "x", "suggested_reply": "y"},
        format="json",
    )
    assert response.status_code == 404


@pytest.mark.parametrize("who", ["nobody", "user", "worker", "no-tenant"])
def test_only_chat_service_with_a_tenant_may_call(tenant_a, api, login_as, chat_service_as, who):
    clients = {
        "nobody": api,
        "user": login_as(tenant_a.owner),
        "worker": chat_service_as(tenant_a, service="ingestion-worker"),
        "no-tenant": chat_service_as(None),
    }
    ticket = make_ticket(tenant_a)
    client = clients[who]

    create = client.post(
        "/internal/v1/tickets",
        {"conversation_id": str(uuid.uuid4()), "reason": "user_requested"},
        format="json",
    )
    suggest = client.put(
        f"/internal/v1/tickets/{ticket.id}/suggestion",
        {"summary": "x", "suggested_reply": "y"},
        format="json",
    )

    expected = 401 if who in ("nobody", "user") else 403
    assert create.status_code == expected
    assert suggest.status_code == expected
    assert count_tickets(tenant_a) == 1


# ---------------------------------------------------------------------
# Privacy: the AI suggestion is stored like agent replies (found by B33)
# ---------------------------------------------------------------------
def test_suggestion_is_stored_without_personal_data(tenant_a, chat_service_as):
    ticket = make_ticket(tenant_a)

    response = chat_service_as(tenant_a).put(
        f"/internal/v1/tickets/{ticket.id}/suggestion",
        {
            "summary": "Customer priya.sharma@example.com wants a refund.",
            "suggested_reply": "We will call you on 98765 43210 today.",
        },
        format="json",
    )

    assert response.status_code == 200, response.content
    stored = reload_ticket(ticket)
    assert "priya.sharma@example.com" not in stored.summary
    assert "<EMAIL_ADDRESS_1>" in stored.summary
    assert "98765 43210" not in stored.suggested_reply
    assert "<PHONE_NUMBER_1>" in stored.suggested_reply
    assert "priya.sharma@example.com" not in response.content.decode()
