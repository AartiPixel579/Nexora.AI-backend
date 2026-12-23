"""B29 "Done when": audit entries appear for each action type.

Each scenario below does one real action through the API and checks that exactly one
audit event with the right action, actor and target was saved. Then: refused attempts
survive the rollback, the log is append-only and per tenant, the list endpoint, the
internal endpoint for other services, and the caller's IP address.
"""

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from django.db import DatabaseError, transaction
from django.test import RequestFactory, override_settings
from django.utils import timezone

from audit.models import AuditEvent
from audit.record import client_ip
from knowledge.models import KnowledgeSource
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import PASSWORD, make_candidate, make_source, make_ticket
from tests.test_api_key_auth import make_key

pytestmark = pytest.mark.django_db

LOGS = "/v1/audit-logs"
INTERNAL = "/internal/v1/audit-events"
PHONE = "98765 43210"


def events_of(tenant, action=None) -> list[AuditEvent]:
    with tenant_transaction(tenant.tenant.id):
        events = AuditEvent.objects.order_by("recorded_at", "id")
        return list(events.filter(action=action) if action else events)


def user(u) -> tuple[str, str]:
    return ("user", str(u.id))


@dataclass
class Expected:
    action: str
    actor: tuple[str, str | None]
    target: tuple[str, str] | None = None
    metadata: dict = field(default_factory=dict)  # must be included in the event's metadata


@dataclass
class Ctx:
    t: object  # TenantData
    login_as: object
    api: object
    chat_service_as: object

    @property
    def owner(self):
        return self.login_as(self.t.owner)


@pytest.fixture
def ctx(tenant_a, login_as, api, chat_service_as):
    return Ctx(tenant_a, login_as, api, chat_service_as)


def ok(response, code=(200, 201, 202, 204)):
    codes = code if isinstance(code, tuple) else (code,)
    assert response.status_code in codes, response.content
    return response


# ---------------------------------------------------------------------
# One scenario per action type
# ---------------------------------------------------------------------
def s_login(c):
    ok(c.api.post("/v1/auth/login", {"email": c.t.owner.email, "password": PASSWORD}))
    return Expected("auth.login", user(c.t.owner), metadata={"ip": "127.0.0.1"})


def s_login_failed(c):
    body = {"email": c.t.owner.email, "password": "wrong-password-123"}
    ok(c.api.post("/v1/auth/login", body), 401)
    return Expected("auth.login_failed", user(c.t.owner), metadata={"reason": "wrong_password"})


def s_refresh_reused(c):
    refresh = c.api.post("/v1/auth/login", {"email": c.t.owner.email, "password": PASSWORD}).json()[
        "refresh"
    ]
    ok(c.api.post("/v1/auth/refresh", {"refresh": refresh}))
    ok(c.api.post("/v1/auth/refresh", {"refresh": refresh}), 401)  # the old one again
    return Expected("auth.refresh_reused", user(c.t.owner))


def s_logout(c):
    refresh = c.api.post("/v1/auth/login", {"email": c.t.owner.email, "password": PASSWORD}).json()[
        "refresh"
    ]
    ok(c.owner.post("/v1/auth/logout", {"refresh": refresh}))
    return Expected("auth.logout", user(c.t.owner))


def s_user_created(c):
    body = {"email": "new@acme.test", "name": "New", "role": "viewer", "password": PASSWORD}
    new = ok(c.owner.post("/v1/users", body)).json()
    return Expected("user.created", user(c.t.owner), ("user", new["id"]), {"role": "viewer"})


def s_user_updated(c):
    viewer = c.t.users["viewer"]
    ok(c.owner.patch(f"/v1/users/{viewer.id}", {"role": "agent"}))
    facts = {"fields": ["role"], "old_role": "viewer", "new_role": "agent"}
    return Expected("user.updated", user(c.t.owner), user(viewer), facts)


def s_user_deactivated(c):
    viewer = c.t.users["viewer"]
    ok(c.owner.delete(f"/v1/users/{viewer.id}"))
    return Expected("user.deactivated", user(c.t.owner), user(viewer))


def s_api_key_created(c):
    key = ok(c.owner.post("/v1/api-keys", {"type": "secret", "name": "CRM"})).json()["api_key"]
    return Expected("api_key.created", user(c.t.owner), ("api_key", key["id"]), {"type": "secret"})


def s_api_key_updated(c):
    api_key, _ = make_key(c.t)
    ok(c.owner.patch(f"/v1/api-keys/{api_key.id}", {"name": "Renamed"}))
    return Expected("api_key.updated", user(c.t.owner), ("api_key", str(api_key.id)))


def s_api_key_rotated(c):
    api_key, _ = make_key(c.t)
    new = ok(c.owner.post(f"/v1/api-keys/{api_key.id}/rotate")).json()["api_key"]
    facts = {"new_key_id": new["id"]}
    return Expected("api_key.rotated", user(c.t.owner), ("api_key", str(api_key.id)), facts)


def s_api_key_revoked(c):
    api_key, _ = make_key(c.t)
    ok(c.owner.post(f"/v1/api-keys/{api_key.id}/revoke"))
    return Expected("api_key.revoked", user(c.t.owner), ("api_key", str(api_key.id)))


def s_settings_updated(c):
    version = c.owner.get("/v1/tenant/settings").json()["version"]
    body = {"expected_version": version, "chatbot_name": "Ava"}
    ok(c.owner.patch("/v1/tenant/settings", body))
    facts = {"fields": ["chatbot_name"], "version": version + 1}
    return Expected(
        "tenant_settings.updated", user(c.t.owner), ("tenant_settings", str(version + 1)), facts
    )


def s_settings_rolled_back(c):
    version = c.owner.get("/v1/tenant/settings").json()["version"]
    c.owner.patch("/v1/tenant/settings", {"expected_version": version, "chatbot_name": "Ava"})
    ok(c.owner.post(f"/v1/tenant/settings/versions/{version}/rollback", {}))
    return Expected(
        "tenant_settings.rolled_back",
        user(c.t.owner),
        ("tenant_settings", str(version)),
        {"to_version": version, "from_version": version + 1},
    )


def s_source_created(c):
    body = {"type": "url", "name": "Help", "url": "https://example.com/help"}
    source = ok(c.owner.post("/v1/knowledge-sources", body)).json()
    target = ("knowledge_source", source["id"])
    return Expected("knowledge_source.created", user(c.t.owner), target, {"type": "url"})


def s_source_updated(c):
    source = make_source(c.t)
    ok(c.owner.patch(f"/v1/knowledge-sources/{source.id}", {"name": "FAQ"}))
    target = ("knowledge_source", str(source.id))
    return Expected("knowledge_source.updated", user(c.t.owner), target, {"fields": ["name"]})


def s_source_new_version(c):
    source = make_source(c.t, status="ready")
    ok(c.owner.post(f"/v1/knowledge-sources/{source.id}/new-version", {}))
    target = ("knowledge_source", str(source.id))
    return Expected("knowledge_source.new_version", user(c.t.owner), target, {"version": 2})


def s_source_version_restored(c):
    source = make_source(c.t, status="ready", url="https://example.com/old", active_version=1)
    ok(c.owner.post(f"/v1/knowledge-sources/{source.id}/new-version", {}))
    with tenant_transaction(c.t.tenant.id):
        KnowledgeSource.objects.filter(id=source.id).update(status="ready", active_version=2)
    request_id = _ask(c, source, {"kind": "restore", "version": 1, "reason": "v2 is wrong"})
    ok(c.owner.post(f"/v1/knowledge-sources/{source.id}/requests/{request_id}/approve"))
    return Expected(
        "knowledge_source.version_restored",
        user(c.t.owner),
        ("knowledge_source", str(source.id)),
        {"version": 1, "request_id": request_id},
    )


def s_source_approved(c):
    source = make_source(c.t)
    ok(c.owner.post(f"/v1/knowledge-sources/{source.id}/approve"))
    target = ("knowledge_source", str(source.id))
    return Expected("knowledge_source.approved", user(c.t.owner), target, {"version": 1})


def s_source_rejected(c):
    source = make_source(c.t)
    ok(c.owner.post(f"/v1/knowledge-sources/{source.id}/reject", {"reason": "Wrong site"}))
    target = ("knowledge_source", str(source.id))
    return Expected("knowledge_source.rejected", user(c.t.owner), target)


def _ask(c, source, body):
    return ok(
        c.owner.post(f"/v1/knowledge-sources/{source.id}/requests", body, format="json")
    ).json()["last_request"]["id"]


def s_source_change_requested(c):
    source = make_source(c.t, status="ready")
    _ask(c, source, {"kind": "delete", "reason": "Old"})
    return Expected(
        "knowledge_source.change_requested",
        user(c.t.owner),
        ("knowledge_source", str(source.id)),
        {"kind": "delete", "version": None},
    )


def s_source_change_rejected(c):
    source = make_source(c.t, status="ready")
    request_id = _ask(c, source, {"kind": "delete", "reason": "Old"})
    ok(
        c.owner.post(
            f"/v1/knowledge-sources/{source.id}/requests/{request_id}/reject",
            {"reason": "Still needed"},
        )
    )
    return Expected(
        "knowledge_source.change_rejected",
        user(c.t.owner),
        ("knowledge_source", str(source.id)),
        {"kind": "delete", "request_id": request_id},
    )


def s_source_deleted(c):
    source = make_source(c.t, status="ready")
    request_id = _ask(c, source, {"kind": "delete", "reason": "Old"})
    ok(c.owner.post(f"/v1/knowledge-sources/{source.id}/requests/{request_id}/approve"))
    return Expected(
        "knowledge_source.deleted",
        user(c.t.owner),
        ("knowledge_source", str(source.id)),
        {"version": None, "request_id": request_id},
    )


def s_ticket_created(c):
    body = {"conversation_id": str(uuid.uuid4()), "reason": "user_requested"}
    ticket = ok(c.chat_service_as(c.t).post("/internal/v1/tickets", body), 201).json()
    facts = {"reason": "user_requested"}
    return Expected("ticket.created", ("service", "chat-service"), ("ticket", ticket["id"]), facts)


def s_ticket_viewed(c):
    ticket = make_ticket(c.t)
    ok(c.login_as(c.t.users["viewer"]).get(f"/v1/tickets/{ticket.id}"))
    target = ("ticket", str(ticket.id))
    return Expected("ticket.viewed", user(c.t.users["viewer"]), target, {"part": "details"})


def s_ticket_history_viewed(c):
    ticket = make_ticket(c.t)
    ok(c.owner.get(f"/v1/tickets/{ticket.id}/events"))
    target = ("ticket", str(ticket.id))
    return Expected("ticket.viewed", user(c.t.owner), target, {"part": "history"})


def s_ticket_assigned(c):
    ticket = make_ticket(c.t)
    agent = c.login_as(c.t.agent)
    ok(agent.post(f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(c.t.agent.id)}))
    facts = {"assignee_id": str(c.t.agent.id)}
    return Expected("ticket.assigned", user(c.t.agent), ("ticket", str(ticket.id)), facts)


def s_ticket_unassigned(c):
    ticket = make_ticket(c.t, assignee=c.t.agent, status="assigned")
    agent = c.login_as(c.t.agent)
    ok(agent.post(f"/v1/tickets/{ticket.id}/assign", {"assignee_id": None}, format="json"))
    return Expected("ticket.unassigned", user(c.t.agent), ("ticket", str(ticket.id)))


def s_ticket_replied(c):
    ticket = make_ticket(c.t, assignee=c.t.agent, status="assigned")
    body = {"message": "Try again now.", "used_suggestion": True}
    ok(c.login_as(c.t.agent).post(f"/v1/tickets/{ticket.id}/replies", body))
    target = ("ticket", str(ticket.id))
    return Expected("ticket.replied", user(c.t.agent), target, {"used_suggestion": True})


def s_ticket_resolved(c):
    ticket = make_ticket(c.t, assignee=c.t.agent, status="assigned")
    body = {"offer_as_knowledge": False, "case_specific": True}
    ok(c.login_as(c.t.agent).post(f"/v1/tickets/{ticket.id}/resolve", body))
    facts = {"offer_as_knowledge": False, "case_specific": True}
    return Expected("ticket.resolved", user(c.t.agent), ("ticket", str(ticket.id)), facts)


def s_ticket_reopened(c):
    ticket = make_ticket(c.t, assignee=c.t.agent, status="resolved")
    ok(c.login_as(c.t.agent).post(f"/v1/tickets/{ticket.id}/reopen", {}))
    return Expected("ticket.reopened", user(c.t.agent), ("ticket", str(ticket.id)))


def s_candidate_updated(c):
    candidate = make_candidate(c.t)
    editor = c.t.users["knowledge_editor"]
    ok(c.login_as(editor).patch(f"/v1/knowledge-candidates/{candidate.id}", {"answer": "New"}))
    target = ("knowledge_candidate", str(candidate.id))
    return Expected("knowledge_candidate.updated", user(editor), target, {"fields": ["answer"]})


def s_candidate_approved(c):
    candidate = make_candidate(c.t)
    body = ok(c.owner.post(f"/v1/knowledge-candidates/{candidate.id}/approve")).json()
    target = ("knowledge_candidate", str(candidate.id))
    facts = {"knowledge_source_id": body["knowledge_source_id"]}
    return Expected("knowledge_candidate.approved", user(c.t.owner), target, facts)


def s_candidate_rejected(c):
    candidate = make_candidate(c.t)
    ok(c.owner.post(f"/v1/knowledge-candidates/{candidate.id}/reject"))
    target = ("knowledge_candidate", str(candidate.id))
    return Expected("knowledge_candidate.rejected", user(c.t.owner), target)


def s_audit_log_viewed(c):
    ok(c.owner.get(LOGS, {"action": "auth.login"}))
    return Expected("audit_log.viewed", user(c.t.owner), metadata={"filters": ["action"]})


def s_access_denied(c):
    viewer = c.t.users["viewer"]
    ok(c.login_as(viewer).post("/v1/api-keys", {"type": "secret", "name": "x"}), 403)
    facts = {"method": "POST", "path": "/v1/api-keys"}
    return Expected("access.denied", user(viewer), metadata=facts)


SCENARIOS = [value for name, value in sorted(globals().items()) if name.startswith("s_")]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.__name__[2:])
def test_each_action_type_is_recorded(ctx, scenario):
    expected = scenario(ctx)

    [event] = events_of(ctx.t, expected.action)  # exactly one
    assert (event.actor_type, event.actor_id) == expected.actor
    if expected.target is None:
        assert event.target_type is None
    else:
        assert (event.target_type, event.target_id) == expected.target
    assert expected.metadata.items() <= event.metadata.items()
    assert event.source == "core"
    assert event.metadata["ip"] == "127.0.0.1"
    assert event.request_id  # links the event to the request's log lines


def test_registration_is_recorded_for_the_new_company(api):
    body = {
        "company_name": "Initech",
        "name": "Peter",
        "email": "peter@initech.test",
        "password": PASSWORD,
    }
    created = api.post("/v1/auth/register", body, format="json").json()

    with tenant_transaction(created["tenant"]["id"]):
        [event] = AuditEvent.objects.filter(action="auth.registered")
    assert (event.actor_type, event.actor_id) == ("user", created["user"]["id"])
    assert (event.target_type, event.target_id) == ("tenant", created["tenant"]["id"])


# ---------------------------------------------------------------------
# Refused attempts
# ---------------------------------------------------------------------
def test_a_deactivated_user_failing_to_log_in_is_recorded(tenant_a, api, login_as):
    viewer = tenant_a.users["viewer"]
    login_as(tenant_a.owner).delete(f"/v1/users/{viewer.id}")

    response = api.post("/v1/auth/login", {"email": viewer.email, "password": PASSWORD})

    assert response.status_code == 401
    [event] = events_of(tenant_a, "auth.login_failed")
    assert event.metadata["reason"] == "inactive"


def test_an_unknown_email_is_not_recorded_and_does_not_fail(tenant_a, api):
    response = api.post("/v1/auth/login", {"email": "nobody@acme.test", "password": "x" * 12})

    assert response.status_code == 401
    assert events_of(tenant_a, "auth.login_failed") == []


def test_a_rolled_back_action_leaves_no_success_event(tenant_a, login_as):
    api_key, _ = make_key(tenant_a)
    owner = login_as(tenant_a.owner)
    owner.post(f"/v1/api-keys/{api_key.id}/revoke")

    again = owner.post(f"/v1/api-keys/{api_key.id}/revoke")  # 409: rolled back

    assert again.status_code == 409
    assert len(events_of(tenant_a, "api_key.revoked")) == 1


def test_a_403_is_recorded_even_though_its_request_is_rolled_back(tenant_a, login_as):
    agent = login_as(tenant_a.agent)
    ticket = make_ticket(tenant_a, assignee=tenant_a.users["admin"], status="assigned")

    response = agent.post(f"/v1/tickets/{ticket.id}/resolve", {"offer_as_knowledge": False})

    assert response.status_code == 403
    [event] = events_of(tenant_a, "access.denied")
    assert event.metadata["path"] == f"/v1/tickets/{ticket.id}/resolve"
    assert event.metadata["reason"]  # the refusal's message
    assert events_of(tenant_a, "ticket.resolved") == []


def test_a_request_without_login_is_not_recorded(tenant_a, api):
    assert api.get(LOGS).status_code == 401
    assert events_of(tenant_a) == []


# ---------------------------------------------------------------------
# Append-only and per tenant
# ---------------------------------------------------------------------
@pytest.mark.parametrize("change", ["update", "delete"])
def test_the_log_cannot_be_changed(tenant_a, login_as, change):
    login_as(tenant_a.owner).get(LOGS)
    with tenant_transaction(tenant_a.tenant.id):
        events = AuditEvent.objects.all()
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            if change == "update":
                events.update(action="nothing.happened")
            else:
                events.delete()
    assert [e.action for e in events_of(tenant_a)] == ["audit_log.viewed"]


def test_a_company_only_sees_its_own_log(tenant_a, tenant_b, login_as):
    login_as(tenant_b.owner).post("/v1/api-keys", {"type": "secret", "name": "B"})
    login_as(tenant_a.owner).post("/v1/api-keys", {"type": "secret", "name": "A"})

    items = login_as(tenant_a.owner).get(LOGS, {"action": "api_key.created"}).json()["items"]

    assert [item["actor"]["id"] for item in items] == [str(tenant_a.owner.id)]


# ---------------------------------------------------------------------
# GET /v1/audit-logs
# ---------------------------------------------------------------------
def test_the_list_shape_newest_first(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    key = owner.post("/v1/api-keys", {"type": "secret", "name": "CRM"}).json()["api_key"]
    owner.post(f"/v1/api-keys/{key['id']}/revoke")

    items = owner.get(LOGS).json()["items"]

    assert [item["action"] for item in items] == ["api_key.revoked", "api_key.created"]
    first = items[0]
    assert set(first) == {
        "id",
        "action",
        "actor",
        "target",
        "occurred_at",
        "request_id",
        "metadata",
    }
    assert first["actor"] == {"type": "user", "id": str(tenant_a.owner.id)}
    assert first["target"] == {"type": "api_key", "id": key["id"]}
    assert first["metadata"]["source"] == "core"


def test_filters_actor_action_and_time(tenant_a, login_as):
    owner, admin = login_as(tenant_a.owner), login_as(tenant_a.users["admin"])
    owner.post("/v1/api-keys", {"type": "secret", "name": "One"})
    admin.post("/v1/api-keys", {"type": "secret", "name": "Two"})
    now = timezone.now()

    by_admin = owner.get(LOGS, {"actor_id": str(tenant_a.users["admin"].id)}).json()
    created = owner.get(LOGS, {"action": "api_key.created"}).json()
    later = owner.get(LOGS, {"from": (now + timedelta(minutes=1)).isoformat()}).json()
    earlier = owner.get(LOGS, {"to": (now - timedelta(minutes=1)).isoformat()}).json()

    assert [i["action"] for i in by_admin["items"]] == ["api_key.created"]
    assert created["total"] == 2
    assert later["items"] == []
    assert earlier["items"] == []


def test_the_list_has_pages(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    for name in ("One", "Two", "Three"):
        owner.post("/v1/api-keys", {"type": "secret", "name": name})

    page = owner.get(LOGS, {"action": "api_key.created", "page": 2, "page_size": 2}).json()

    assert page["total"] == 3
    assert len(page["items"]) == 1


def test_a_wrong_date_filter_is_refused(tenant_a, login_as):
    response = login_as(tenant_a.owner).get(LOGS, {"from": "yesterday"})

    assert response.status_code == 400


# ---------------------------------------------------------------------
# POST /internal/v1/audit-events (other services)
# ---------------------------------------------------------------------
def event_in(**overrides):
    body = {
        "action": "conversation.exported",
        "actor": {"type": "user", "id": str(uuid.uuid4())},
        "target": {"type": "conversation", "id": str(uuid.uuid4())},
        "occurred_at": timezone.now().isoformat(),
        "request_id": "req-123",
        "metadata": {"format": "pdf"},
    }
    body.update(overrides)
    return body


def test_a_service_reports_events(tenant_a, chat_service_as, login_as):
    response = chat_service_as(tenant_a).post(
        INTERNAL, {"events": [event_in(), event_in(action="form.submitted")]}, format="json"
    )

    assert response.status_code == 202
    assert response.json() == {"accepted": 2}
    items = login_as(tenant_a.owner).get(LOGS, {"action": "form.submitted"}).json()["items"]
    assert items[0]["metadata"] == {"format": "pdf", "source": "chat-service"}
    assert items[0]["request_id"] == "req-123"


def test_service_metadata_passes_the_privacy_layers(tenant_a, chat_service_as):
    body = {"events": [event_in(metadata={"note": f"Customer phone {PHONE}", "pages": 3})]}

    chat_service_as(tenant_a).post(INTERNAL, body, format="json")

    [event] = events_of(tenant_a, "conversation.exported")
    assert PHONE not in event.metadata["note"]
    assert event.metadata["pages"] == 3


def test_a_time_in_the_future_is_capped_at_now(tenant_a, chat_service_as):
    future = (timezone.now() + timedelta(days=365)).isoformat()

    chat_service_as(tenant_a).post(
        INTERNAL, {"events": [event_in(occurred_at=future)]}, format="json"
    )

    [event] = events_of(tenant_a, "conversation.exported")
    assert event.occurred_at <= timezone.now()


@pytest.mark.parametrize(
    "body",
    [
        {"events": []},
        {"events": [event_in()] * 101},
        {"events": [event_in(action="Not An Action")]},
        {"events": [event_in(actor={"type": "robot", "id": "x"})]},
        {"events": [event_in(metadata={"blob": "x" * 5000})]},
        {"events": [event_in(request_id="has spaces")]},
    ],
    ids=["empty", "over-100", "bad-action", "bad-actor", "metadata-too-big", "bad-request-id"],
)
def test_bad_service_events_are_refused(tenant_a, chat_service_as, body):
    response = chat_service_as(tenant_a).post(INTERNAL, body, format="json")

    assert response.status_code == 400
    assert events_of(tenant_a) == []


def test_a_service_token_needs_a_tenant(tenant_a, chat_service_as):
    response = chat_service_as(None).post(INTERNAL, {"events": [event_in()]}, format="json")

    assert response.status_code == 403


def test_a_user_cannot_write_audit_events(tenant_a, login_as):
    response = login_as(tenant_a.owner).post(INTERNAL, {"events": [event_in()]}, format="json")

    assert response.status_code == 401
    assert events_of(tenant_a, "conversation.exported") == []


# ---------------------------------------------------------------------
# The caller's IP address
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "hops, forwarded, remote, expected",
    [
        (0, "203.0.113.9", "10.0.0.5", "10.0.0.5"),  # header ignored
        (1, "203.0.113.9", "10.0.0.5", "203.0.113.9"),  # one proxy of ours
        (1, "6.6.6.6, 203.0.113.9", "10.0.0.5", "203.0.113.9"),  # faked left part ignored
        (2, "203.0.113.9, 10.0.0.7", "10.0.0.5", "203.0.113.9"),  # two proxies
        (2, "203.0.113.9", "10.0.0.5", "10.0.0.5"),  # fewer entries than hops
        (1, "not-an-ip", "10.0.0.5", None),
        (0, "", "2001:db8::1", "2001:db8::1"),
    ],
)
def test_client_ip(hops, forwarded, remote, expected):
    request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR=forwarded, REMOTE_ADDR=remote)

    with override_settings(TRUSTED_PROXY_HOPS=hops):
        assert client_ip(request) == expected
