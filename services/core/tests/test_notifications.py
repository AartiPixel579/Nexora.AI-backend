"""The notification bell (decision 0028): things to do for approvers, news about your own
things, mark as read, roles and tenant isolation."""

from datetime import timedelta

import pytest
from django.utils import timezone
from notifications.models import NotificationState

from knowledge.models import KnowledgeSourceRequest, KnowledgeSourceVersion
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_candidate, make_source, update_source

pytestmark = pytest.mark.django_db

BELL = "/v1/notifications"
READ = "/v1/notifications/read"
SOURCES = "/v1/knowledge-sources"


def bell(client) -> dict:
    response = client.get(BELL)
    assert response.status_code == 200, response.content
    return response.json()


def kinds(body) -> list[str]:
    return [item["kind"] for item in body["items"]]


def add_website(client, name="Help centre") -> str:
    response = client.post(
        SOURCES, {"type": "url", "name": name, "url": "https://example.com"}, format="json"
    )
    assert response.status_code == 201, response.content
    return response.json()["id"]


def ask_delete(client, source_id, reason="Old") -> str:
    response = client.post(
        f"{SOURCES}/{source_id}/requests", {"kind": "delete", "reason": reason}, format="json"
    )
    assert response.status_code == 201, response.content
    return response.json()["last_request"]["id"]


# ---------------------------------------------------------------------
# To do (owner, admin; learned answers also editors)
# ---------------------------------------------------------------------
def test_an_owner_sees_what_waits_for_approval(tenant_a, login_as):
    editor = login_as(tenant_a.users["knowledge_editor"])
    add_website(editor, "Price list")
    ready = make_source(tenant_a, status="ready", name="FAQ")
    ask_delete(editor, ready.id, reason="Replaced")
    make_candidate(tenant_a)

    body = bell(login_as(tenant_a.owner))

    assert body["count"] == 3
    assert sorted(kinds(body)) == ["candidate_waiting", "request_waiting", "source_waiting"]
    texts = {item["kind"]: item for item in body["items"]}
    assert texts["source_waiting"]["text"] == '"Price list" (version 1) is waiting for approval.'
    assert texts["source_waiting"]["link"] == "/knowledge?status=pending"
    assert texts["request_waiting"]["text"] == (
        'Acme Knowledge Editor asked to delete "FAQ": "Replaced"'
    )
    assert texts["candidate_waiting"]["link"] == "/learned-answers"
    assert all(item["unread"] for item in body["items"])


def test_things_to_do_go_away_once_handled(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    source_id = add_website(login_as(tenant_a.users["knowledge_editor"]))
    assert bell(owner)["count"] == 1

    owner.post(f"{SOURCES}/{source_id}/approve")

    assert bell(owner)["count"] == 0


def test_marking_as_read_does_not_hide_things_to_do(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    add_website(login_as(tenant_a.users["knowledge_editor"]))

    assert owner.post(READ).status_code == 204

    assert bell(owner)["count"] == 1


def test_an_editor_approves_nothing_so_has_nothing_waiting(tenant_a, login_as):
    # Learned answers wait for an owner or admin (0013 update), like sources
    add_website(login_as(tenant_a.owner))
    make_candidate(tenant_a)

    body = bell(login_as(tenant_a.users["knowledge_editor"]))

    assert "candidate_waiting" not in kinds(body)
    assert "source_waiting" not in kinds(body)


@pytest.mark.parametrize("role", ["viewer", "agent"])
def test_viewers_and_agents_have_nothing_to_do(tenant_a, login_as, role):
    add_website(login_as(tenant_a.owner))
    make_candidate(tenant_a)

    assert bell(login_as(tenant_a.users[role])) == {"count": 0, "items": []}


# ---------------------------------------------------------------------
# News about your own things
# ---------------------------------------------------------------------
def test_an_editor_hears_that_their_source_was_approved_then_marks_it_read(tenant_a, login_as):
    editor = login_as(tenant_a.users["knowledge_editor"])
    source_id = add_website(editor, "Price list")
    login_as(tenant_a.owner).post(f"{SOURCES}/{source_id}/approve")

    body = bell(editor)

    assert body["count"] == 1
    [news] = body["items"]
    assert news["kind"] == "version_approved"
    assert news["text"] == 'Your "Price list" (version 1) was approved by Acme Owner (Owner).'
    assert news["unread"] is True

    editor.post(READ)

    after = bell(editor)
    assert after["count"] == 0
    assert after["items"][0]["unread"] is False  # still listed, just read


def test_a_rejection_says_why(tenant_a, login_as):
    editor = login_as(tenant_a.users["knowledge_editor"])
    source_id = add_website(editor, "Price list")
    login_as(tenant_a.users["admin"]).post(
        f"{SOURCES}/{source_id}/reject", {"reason": "Old prices"}, format="json"
    )

    [news] = bell(editor)["items"]

    assert news["kind"] == "version_rejected"
    assert news["text"] == (
        'Your "Price list" (version 1) was rejected by Acme Admin (Admin): "Old prices"'
    )


def test_ready_and_failed_sources_are_news_for_who_added_them(tenant_a, login_as):
    editor = login_as(tenant_a.users["knowledge_editor"])
    ready_id = add_website(editor, "Ready one")
    failed_id = add_website(editor, "Broken one")
    update_source(tenant_a, ready_id, status="ready", last_ingested_at=timezone.now())
    update_source(tenant_a, failed_id, status="failed", status_detail="The website said 403")

    body = bell(editor)

    texts = {item["kind"]: item["text"] for item in body["items"]}
    assert texts["version_ready"] == (
        'Your "Ready one" (version 1) is ready: the chatbot answers from it.'
    )
    assert texts["version_failed"] == (
        'Your "Broken one" (version 1) could not be read: The website said 403'
    )
    assert body["count"] == 2


def test_a_decided_request_is_news_for_who_asked(tenant_a, login_as):
    editor = login_as(tenant_a.users["knowledge_editor"])
    source = make_source(tenant_a, status="ready", name="FAQ")
    request_id = ask_delete(editor, source.id)
    login_as(tenant_a.owner).post(
        f"{SOURCES}/{source.id}/requests/{request_id}/reject",
        {"reason": "Still used by sales"},
        format="json",
    )

    [news] = bell(editor)["items"]

    assert news["kind"] == "request_rejected"
    assert news["text"] == (
        'Your request to delete "FAQ" was rejected by Acme Owner (Owner): "Still used by sales"'
    )


def test_what_you_decided_yourself_is_no_news(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    source_id = add_website(owner)
    owner.post(f"{SOURCES}/{source_id}/approve")

    assert bell(owner) == {"count": 0, "items": []}


def test_news_older_than_30_days_is_left_out(tenant_a, login_as):
    editor = login_as(tenant_a.users["knowledge_editor"])
    source_id = add_website(editor)
    login_as(tenant_a.owner).post(f"{SOURCES}/{source_id}/approve")
    with tenant_transaction(tenant_a.tenant.id):
        KnowledgeSourceVersion.objects.filter(source_id=source_id).update(
            reviewed_at=timezone.now() - timedelta(days=31)
        )

    assert bell(editor)["count"] == 0


def test_someone_elses_news_is_not_yours(tenant_a, login_as):
    editor = login_as(tenant_a.users["knowledge_editor"])
    source_id = add_website(editor)
    login_as(tenant_a.owner).post(f"{SOURCES}/{source_id}/approve")

    assert bell(login_as(tenant_a.users["viewer"]))["count"] == 0


# ---------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------
def test_another_companys_things_never_show(tenant_a, tenant_b, login_as):
    add_website(login_as(tenant_b.users["knowledge_editor"]))
    their = make_source(tenant_b, status="ready")
    ask_delete(login_as(tenant_b.owner), their.id)
    make_candidate(tenant_b)

    assert bell(login_as(tenant_a.owner)) == {"count": 0, "items": []}


def test_the_read_time_is_kept_per_user_with_row_level_security(tenant_a, tenant_b, login_as):
    login_as(tenant_b.owner).post(READ)

    with tenant_transaction(tenant_a.tenant.id):
        assert NotificationState.objects.count() == 0
    with tenant_transaction(tenant_b.tenant.id):
        assert NotificationState.objects.count() == 1


def test_not_without_a_login(api):
    assert api.get(BELL).status_code == 401
    assert api.post(READ).status_code == 401


def test_requests_waiting_are_counted_once(tenant_a, login_as):
    source = make_source(tenant_a, status="ready")
    ask_delete(login_as(tenant_a.owner), source.id)
    with tenant_transaction(tenant_a.tenant.id):
        assert KnowledgeSourceRequest.objects.count() == 1

    assert bell(login_as(tenant_a.users["admin"]))["count"] == 1
