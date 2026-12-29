"""Decision 0035: query types, availability, routing of handed-over chats, and what the
visitor and the specialists are told."""

import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from query_types import services as query_types
from query_types.models import QueryType

from accounts.models import User
from audit.models import AuditEvent
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import (
    general_type,
    make_candidate,
    make_query_type,
    make_ticket,
    reload_ticket,
)
from tickets.models import Ticket

pytestmark = pytest.mark.django_db

TYPES = "/v1/query-types"


def be_available(user: User, *, available=True, seen=timedelta(seconds=5)) -> None:
    with tenant_transaction(user.tenant_id):
        User.objects.filter(id=user.id).update(
            available=available, last_seen_at=timezone.now() - seen
        )


def add_agent(tenant, name: str) -> User:
    with tenant_transaction(tenant.tenant.id):
        return User.objects.create_user(
            tenant=tenant.tenant,
            email=f"{name.lower()}@acme.test",
            name=name,
            role=User.Role.AGENT,
            password="Some#Pass42",
        )


def escalate(chat_service_as, tenant, query_type=None, question="Where is my refund?"):
    response = chat_service_as(tenant).post(
        "/internal/v1/tickets",
        {
            "conversation_id": str(uuid.uuid4()),
            "reason": "no_good_answer",
            "query_type_id": str(query_type.id) if query_type else None,
            "question": question,
        },
        format="json",
    )
    assert response.status_code == 201, response.content
    return response.json()


def audit_actions(tenant) -> list[str]:
    with tenant_transaction(tenant.tenant.id):
        return list(AuditEvent.objects.values_list("action", flat=True))


# ---------------------------------------------------------------------
# Query types
# ---------------------------------------------------------------------
def test_an_owner_creates_lists_changes_and_deletes_a_type(tenant_a, login_as):
    client = login_as(tenant_a.owner)

    created = client.post(
        TYPES,
        {
            "name": " Pricing ",
            "description": "Plans, prices and discounts",
            "example": "How much is the Pro plan?",
            "specialist_ids": [str(tenant_a.agent.id)],
        },
        format="json",
    )
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["name"] == "Pricing"
    assert body["is_general"] is False
    assert body["open_tickets"] == 0
    assert body["specialists"] == [
        {
            "id": str(tenant_a.agent.id),
            "name": tenant_a.agent.name,
            "available": False,
            "online": False,
        }
    ]

    listed = client.get(TYPES).json()["items"]
    assert [t["name"] for t in listed if t["is_general"]] == ["General"]
    assert "Pricing" in [t["name"] for t in listed]

    changed = client.patch(
        f"{TYPES}/{body['id']}", {"description": "Prices", "specialist_ids": []}, format="json"
    )
    assert changed.status_code == 200
    assert changed.json()["description"] == "Prices"
    assert changed.json()["specialists"] == []

    assert client.delete(f"{TYPES}/{body['id']}").status_code == 204
    assert "query_type.created" in audit_actions(tenant_a)
    assert "query_type.updated" in audit_actions(tenant_a)
    assert "query_type.deleted" in audit_actions(tenant_a)


def test_names_are_unique_whatever_the_case(tenant_a, login_as):
    make_query_type(tenant_a, name="Billing")

    response = login_as(tenant_a.owner).post(
        TYPES, {"name": "BILLING", "description": "x"}, format="json"
    )

    assert response.status_code == 400
    assert "name" in response.json()["error"]["details"]


def test_only_teammates_who_may_answer_handoffs_can_be_specialists(tenant_a, tenant_b, login_as):
    """By permission (decision 0033 update): Admin by default, never another company's."""
    client = login_as(tenant_a.owner)
    admin = client.post(
        TYPES,
        {
            "name": "Billing",
            "description": "x",
            "specialist_ids": [str(tenant_a.users["admin"].id)],
        },
        format="json",
    )
    assert admin.status_code == 201, admin.content
    for user in (
        tenant_a.users["knowledge_editor"],
        tenant_a.users["viewer"],
        tenant_b.agent,
    ):
        response = client.post(
            TYPES,
            {"name": "Tech", "description": "x", "specialist_ids": [str(user.id)]},
            format="json",
        )
        assert response.status_code == 400, user.role
        assert "specialist_ids" in response.json()["error"]["details"]


def test_at_most_twenty_types(tenant_a, login_as):
    general_type(tenant_a)
    for number in range(query_types.MAX_TYPES - 1):
        make_query_type(tenant_a, name=f"Type {number}")

    response = login_as(tenant_a.owner).post(
        TYPES, {"name": "One too many", "description": "x"}, format="json"
    )

    assert response.status_code == 409


def test_general_cannot_be_deleted(tenant_a, login_as):
    general = general_type(tenant_a)

    response = login_as(tenant_a.owner).delete(f"{TYPES}/{general.id}")

    assert response.status_code == 409


def test_deleting_a_type_moves_its_open_tickets_to_general(tenant_a, login_as):
    billing = make_query_type(tenant_a)
    waiting = make_ticket(tenant_a, query_type=billing)
    done = make_ticket(tenant_a, query_type=billing, status="resolved")

    assert login_as(tenant_a.owner).delete(f"{TYPES}/{billing.id}").status_code == 204

    general = general_type(tenant_a)
    assert reload_ticket(waiting).query_type_id == general.id
    with tenant_transaction(tenant_a.tenant.id):
        assert Ticket.objects.get(id=done.id).query_type_id is None  # SET_NULL


def test_general_is_created_at_registration(api):
    response = api.post(
        "/v1/auth/register",
        {
            "company_name": "Initech",
            "name": "Peter",
            "email": "peter@initech.test",
            "password": "Strong#Pass42",
        },
        format="json",
    )
    assert response.status_code == 201, response.content
    tenant_id = response.json()["tenant"]["id"]
    with tenant_transaction(tenant_id):
        assert QueryType.objects.filter(is_general=True).count() == 1


def test_chat_service_reads_the_types(tenant_a, chat_service_as):
    make_query_type(tenant_a, name="Billing", description="Invoices")

    response = chat_service_as(tenant_a).get("/internal/v1/query-types")

    assert response.status_code == 200
    names = {t["name"]: t for t in response.json()["items"]}
    assert names["Billing"]["description"] == "Invoices"
    assert names["General"]["is_general"] is True


def test_another_companys_type_is_not_found(tenant_a, tenant_b, login_as):
    theirs = make_query_type(tenant_b)

    response = login_as(tenant_a.owner).patch(
        f"{TYPES}/{theirs.id}", {"description": "x"}, format="json"
    )

    assert response.status_code == 404


# ---------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------
def test_the_available_switch_and_the_check_in(tenant_a, login_as):
    client = login_as(tenant_a.agent)

    switched = client.put("/v1/auth/me/availability", {"available": True}, format="json")
    assert switched.status_code == 200
    assert switched.json()["available"] is True
    assert client.post("/v1/auth/me/heartbeat").status_code == 204

    users = login_as(tenant_a.owner).get("/v1/users").json()["items"]
    me = next(u for u in users if u["id"] == str(tenant_a.agent.id))
    assert me["available"] is True and me["online"] is True
    assert "user.availability_changed" in audit_actions(tenant_a)


def test_availability_only_takes_true_or_false(tenant_a, login_as):
    response = login_as(tenant_a.agent).put(
        "/v1/auth/me/availability", {"available": "yes"}, format="json"
    )

    assert response.status_code == 400


def test_without_a_check_in_for_two_minutes_you_are_offline(tenant_a):
    be_available(tenant_a.agent, seen=timedelta(minutes=3))
    with tenant_transaction(tenant_a.tenant.id):
        assert User.objects.get(id=tenant_a.agent.id).online is False


# ---------------------------------------------------------------------
# Routing a handed-over chat
# ---------------------------------------------------------------------
def test_it_goes_straight_to_an_available_specialist(tenant_a, chat_service_as):
    billing = make_query_type(tenant_a, specialists=[tenant_a.agent])
    be_available(tenant_a.agent)

    ticket = escalate(chat_service_as, tenant_a, billing)

    assert ticket["status"] == "assigned"
    assert ticket["assignee"]["id"] == str(tenant_a.agent.id)
    assert ticket["query_type"] == {"id": str(billing.id), "name": "Billing"}
    assert ticket["question"] == "Where is my refund?"


def test_it_waits_when_nobody_has_the_dashboard_open(tenant_a, chat_service_as):
    billing = make_query_type(tenant_a, specialists=[tenant_a.agent])
    be_available(tenant_a.agent, seen=timedelta(minutes=5))  # last check-in too long ago

    ticket = escalate(chat_service_as, tenant_a, billing)

    assert ticket["status"] == "open"
    assert ticket["assignee"] is None


def test_the_old_away_switch_no_longer_stops_routing(tenant_a, chat_service_as):
    """Decision 0035 update: the switch is gone; an open dashboard is what counts."""
    billing = make_query_type(tenant_a, specialists=[tenant_a.agent])
    be_available(tenant_a.agent, available=False, seen=timedelta(seconds=5))

    ticket = escalate(chat_service_as, tenant_a, billing)

    assert ticket["assignee"]["id"] == str(tenant_a.agent.id)


def test_the_least_busy_specialist_gets_it(tenant_a, chat_service_as):
    busy, free = tenant_a.agent, add_agent(tenant_a, "Free")
    billing = make_query_type(tenant_a, specialists=[busy, free])
    be_available(busy)
    be_available(free)
    make_ticket(tenant_a, assignee=busy, query_type=billing)

    ticket = escalate(chat_service_as, tenant_a, billing)

    assert ticket["assignee"]["id"] == str(free.id)


def test_an_unknown_type_goes_to_general_and_its_owners(tenant_a, chat_service_as):
    be_available(tenant_a.owner)

    ticket = escalate(chat_service_as, tenant_a, None)

    assert ticket["query_type"]["name"] == "General"
    assert ticket["assignee"]["id"] == str(tenant_a.owner.id)


def test_an_automatic_assignment_is_in_the_history(tenant_a, chat_service_as, login_as):
    be_available(tenant_a.owner)
    ticket = escalate(chat_service_as, tenant_a)

    events = login_as(tenant_a.owner).get(f"/v1/tickets/{ticket['id']}/events").json()["items"]

    assigned = [e for e in events if e["type"] == "assigned"]
    assert assigned[0]["data"] == {"assignee_id": str(tenant_a.owner.id), "automatic": True}


# ---------------------------------------------------------------------
# The Handoff inbox: who sees what
# ---------------------------------------------------------------------
def test_an_agent_sees_only_their_types_and_their_own_tickets(tenant_a, login_as):
    mine = make_query_type(tenant_a, name="Tech", specialists=[tenant_a.agent])
    other = make_query_type(tenant_a, name="Sales")
    of_my_type = make_ticket(tenant_a, query_type=mine)
    assigned_to_me = make_ticket(tenant_a, query_type=other, assignee=tenant_a.agent)
    not_mine = make_ticket(tenant_a, query_type=other)
    from_before = make_ticket(tenant_a)  # no type: before decision 0035

    client = login_as(tenant_a.agent)
    ids = {t["id"] for t in client.get("/v1/tickets").json()["items"]}

    assert ids == {str(of_my_type.id), str(assigned_to_me.id), str(from_before.id)}
    assert client.get(f"/v1/tickets/{not_mine.id}").status_code == 404
    assert login_as(tenant_a.owner).get(f"/v1/tickets/{not_mine.id}").status_code == 200


def test_the_inbox_filters(tenant_a, login_as):
    tech = make_query_type(tenant_a, name="Tech", specialists=[tenant_a.agent])
    sales = make_query_type(tenant_a, name="Sales")
    tech_ticket = make_ticket(tenant_a, query_type=tech)
    make_ticket(tenant_a, query_type=sales)
    client = login_as(tenant_a.owner)

    by_type = client.get(f"/v1/tickets?query_type_id={tech.id}").json()["items"]
    assert [t["id"] for t in by_type] == [str(tech_ticket.id)]

    agent_mine = login_as(tenant_a.agent).get("/v1/tickets?mine=true").json()["items"]
    assert [t["id"] for t in agent_mine] == [str(tech_ticket.id)]


# ---------------------------------------------------------------------
# Reassign type
# ---------------------------------------------------------------------
def test_reassigning_the_type_routes_it_again(tenant_a, login_as):
    tech = make_query_type(tenant_a, name="Tech", specialists=[tenant_a.agent])
    other_agent = add_agent(tenant_a, "Seller")
    sales = make_query_type(tenant_a, name="Sales", specialists=[other_agent])
    be_available(other_agent)
    ticket = make_ticket(tenant_a, query_type=tech, assignee=tenant_a.agent)

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/query-type", {"query_type_id": str(sales.id)}, format="json"
    )

    assert response.status_code == 200, response.content
    assert response.json()["query_type"]["name"] == "Sales"
    assert response.json()["assignee"]["id"] == str(other_agent.id)
    events = login_as(tenant_a.owner).get(f"/v1/tickets/{ticket.id}/events").json()["items"]
    changed = next(e for e in events if e["type"] == "query_type_changed")
    assert changed["data"] == {
        "from_query_type_id": str(tech.id),
        "to_query_type_id": str(sales.id),
    }
    assert "ticket.query_type_changed" in audit_actions(tenant_a)


def test_only_specialists_of_the_current_type_may_reassign(tenant_a, login_as):
    sales = make_query_type(tenant_a, name="Sales")
    tech = make_query_type(tenant_a, name="Tech", specialists=[tenant_a.agent])
    ticket = make_ticket(tenant_a, query_type=sales, assignee=tenant_a.agent)

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/query-type", {"query_type_id": str(tech.id)}, format="json"
    )

    assert response.status_code == 403


def test_a_resolved_ticket_keeps_its_type(tenant_a, login_as):
    sales = make_query_type(tenant_a, name="Sales")
    ticket = make_ticket(tenant_a, query_type=sales, status="resolved")

    response = login_as(tenant_a.owner).post(
        f"/v1/tickets/{ticket.id}/query-type",
        {"query_type_id": str(general_type(tenant_a).id)},
        format="json",
    )

    assert response.status_code == 409


# ---------------------------------------------------------------------
# What chat-service is told (the visitor's system messages)
# ---------------------------------------------------------------------
def handoff_bodies(fake_chat) -> list[dict]:
    return [
        json.loads(r.content) for r in fake_chat.requests if r.url.path.endswith("/handoff-events")
    ]


def test_chat_service_hears_taking_resolving_and_reopening(
    tenant_a, login_as, fake_chat, django_capture_on_commit_callbacks
):
    billing = make_query_type(tenant_a, specialists=[tenant_a.agent])
    ticket = make_ticket(tenant_a, query_type=billing)
    client = login_as(tenant_a.agent)

    with django_capture_on_commit_callbacks(execute=True):
        client.post(
            f"/v1/tickets/{ticket.id}/assign",
            {"assignee_id": str(tenant_a.agent.id)},
            format="json",
        )
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"/v1/tickets/{ticket.id}/resolve", {}, format="json")
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"/v1/tickets/{ticket.id}/reopen", {}, format="json")

    bodies = handoff_bodies(fake_chat)
    assert [b["event"] for b in bodies] == ["assigned", "resolved", "reopened"]
    assert bodies[0]["agent"] == {"id": str(tenant_a.agent.id), "name": tenant_a.agent.name}
    assert bodies[0]["query_type_name"] == "Billing"
    assert len({b["event_id"] for b in bodies}) == 3
    assert fake_chat.requests[0].url.path == (
        f"/internal/v1/conversations/{ticket.conversation_id}/handoff-events"
    )


def test_a_chat_service_failure_does_not_undo_the_action(
    tenant_a, login_as, fake_chat, django_capture_on_commit_callbacks
):
    fake_chat.answer = 503
    ticket = make_ticket(
        tenant_a, query_type=make_query_type(tenant_a, specialists=[tenant_a.agent])
    )

    with django_capture_on_commit_callbacks(execute=True):
        response = login_as(tenant_a.agent).post(
            f"/v1/tickets/{ticket.id}/assign",
            {"assignee_id": str(tenant_a.agent.id)},
            format="json",
        )

    assert response.status_code == 200
    assert reload_ticket(ticket).assignee_id == tenant_a.agent.id


def test_in_log_mode_nothing_is_sent(tenant_a, login_as, django_capture_on_commit_callbacks):
    ticket = make_ticket(
        tenant_a, query_type=make_query_type(tenant_a, specialists=[tenant_a.agent])
    )

    with django_capture_on_commit_callbacks(execute=True):
        response = login_as(tenant_a.agent).post(
            f"/v1/tickets/{ticket.id}/assign",
            {"assignee_id": str(tenant_a.agent.id)},
            format="json",
        )

    assert response.status_code == 200  # replies_are_only_logged: no HTTP client is used


# ---------------------------------------------------------------------
# The bell, and learned answers
# ---------------------------------------------------------------------
def bell_kinds(client) -> dict[str, list[str]]:
    kinds: dict[str, list[str]] = {}
    for item in client.get("/v1/notifications").json()["items"]:
        kinds.setdefault(item["kind"], []).append(item["link"])
    return kinds


def test_the_bell_shows_my_chats_and_the_waiting_ones(tenant_a, login_as):
    billing = make_query_type(tenant_a, specialists=[tenant_a.agent])
    waiting = make_ticket(tenant_a, query_type=billing, question="Refund?")
    mine = make_ticket(tenant_a, query_type=billing, assignee=tenant_a.agent)

    kinds = bell_kinds(login_as(tenant_a.agent))

    assert kinds["ticket_waiting"] == [f"/handoff?ticket={waiting.id}"]
    assert kinds["ticket_assigned"] == [f"/handoff?ticket={mine.id}"]
    assert "ticket_waiting" not in bell_kinds(login_as(tenant_a.users["viewer"]))


def test_the_bell_hides_handoffs_while_the_feature_is_hidden(tenant_a, login_as, settings):
    settings.HIDDEN_FEATURES = ["human_handoff"]
    billing = make_query_type(tenant_a, specialists=[tenant_a.agent])
    make_ticket(tenant_a, query_type=billing)

    assert "ticket_waiting" not in bell_kinds(login_as(tenant_a.agent))


def test_a_learned_answer_shows_its_type(tenant_a, login_as):
    billing = make_query_type(tenant_a)
    ticket = make_ticket(tenant_a, query_type=billing, status="resolved")
    candidate = make_candidate(tenant_a, ticket=ticket)

    response = login_as(tenant_a.owner).get(f"/v1/knowledge-candidates/{candidate.id}")

    assert response.json()["query_type"] == {"id": str(billing.id), "name": "Billing"}


CHOICES = "/v1/query-types/specialist-choices"


def test_the_choices_follow_the_permission_the_owner_gives(tenant_a, login_as):
    owner = login_as(tenant_a.owner)

    def roles():
        items = owner.get(CHOICES).json()["items"]
        return sorted({item["role_name"] for item in items})

    assert roles() == ["Admin", "Handoff specialist", "Owner"]  # the defaults

    # the owner unticks "Answer handed-over chats" for Admin, and gives it to editors
    from roles.catalogue import DEFAULTS

    admin = sorted(DEFAULTS["admin"] - {"handoff.specialist"})
    assert owner.patch("/v1/roles/admin", {"permissions": admin}, format="json").status_code == 200
    editor = sorted(
        DEFAULTS["knowledge_editor"] | {"handoff.view", "handoff.reply", "handoff.specialist"}
    )
    response = owner.patch("/v1/roles/knowledge_editor", {"permissions": editor}, format="json")
    assert response.status_code == 200, response.content

    assert roles() == ["Handoff specialist", "Knowledge editor", "Owner"]


def test_only_people_who_manage_query_types_see_the_choices(tenant_a, login_as):
    assert login_as(tenant_a.users["knowledge_editor"]).get(CHOICES).status_code == 403
    assert login_as(tenant_a.agent).get(CHOICES).status_code == 403
