"""Version history of knowledge sources, with the acknowledgement of each version.

Who added a version and who approved or rejected it are kept with the name and role they had
at that moment (decision 0026). Making an older version live again and deleting are requests
with a reason that an owner or admin approves (decision 0027).
"""

import pytest
from django.conf import settings

from accounts.models import User
from knowledge import storage
from knowledge.models import KnowledgeSource, KnowledgeSourceRequest, KnowledgeSourceVersion
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import (
    DOCX_BYTES,
    PDF_BYTES,
    make_candidate,
    make_source,
    reload,
    source_by_id,
    update_source,
)
from tests.test_api_key_auth import make_key

pytestmark = pytest.mark.django_db

SOURCES = "/v1/knowledge-sources"


def records_of(source_or_id, tenant) -> list[KnowledgeSourceVersion]:
    source_id = getattr(source_or_id, "id", source_or_id)
    with tenant_transaction(tenant.tenant.id):
        return list(KnowledgeSourceVersion.objects.filter(source_id=source_id).order_by("version"))


def versions_of(client, source_id) -> list[dict]:
    response = client.get(f"{SOURCES}/{source_id}/versions")
    assert response.status_code == 200, response.content
    return response.json()["items"]


def set_role(user: User, role: str) -> None:
    with tenant_transaction(user.tenant_id):
        User.objects.filter(id=user.id).update(role=role)
    user.role = role


def add_website(client, url="https://example.com/help") -> str:
    body = {"type": "url", "name": "Help centre", "url": url}
    response = client.post(SOURCES, body, format="json")
    assert response.status_code == 201, response.content
    return response.json()["id"]


def add_document(client, object_key) -> str:
    body = {"type": "file", "name": "Guide", "object_key": object_key}
    response = client.post(SOURCES, body, format="json")
    assert response.status_code == 201, response.content
    return response.json()["id"]


def error(response) -> dict:
    return response.json()["error"]


# ---------------------------------------------------------------------
# Acknowledgement: who and when, with the role at that moment
# ---------------------------------------------------------------------
def test_adding_and_approving_are_recorded_with_name_role_and_time(tenant_a, login_as):
    editor = tenant_a.users["knowledge_editor"]
    source_id = add_website(login_as(editor))

    approve = login_as(tenant_a.owner).post(f"{SOURCES}/{source_id}/approve")

    assert approve.status_code == 200, approve.content
    body = approve.json()
    assert body["version_added_by"] == {
        "id": str(editor.id),
        "name": editor.name,
        "role": "knowledge_editor",
    }
    assert body["version_added_at"] is not None
    assert body["version_review"] == "approved"
    assert body["version_reviewed_by"] == {
        "id": str(tenant_a.owner.id),
        "name": tenant_a.owner.name,
        "role": "owner",
    }
    assert body["version_reviewed_at"] == body["approved_at"]


def test_the_role_stays_the_one_they_had_at_that_moment(tenant_a, login_as):
    editor = tenant_a.users["knowledge_editor"]
    source_id = add_website(login_as(editor))

    set_role(editor, "viewer")  # promoted, demoted, renamed... later
    with tenant_transaction(tenant_a.tenant.id):
        User.objects.filter(id=editor.id).update(name="Someone Else")

    body = login_as(tenant_a.owner).get(f"{SOURCES}/{source_id}").json()
    assert body["version_added_by"]["role"] == "knowledge_editor"
    assert body["version_added_by"]["name"] == "Acme Knowledge Editor"


def test_a_rejection_is_recorded_with_its_reason(tenant_a, login_as):
    source_id = add_website(login_as(tenant_a.users["knowledge_editor"]))
    admin = tenant_a.users["admin"]

    response = login_as(admin).post(
        f"{SOURCES}/{source_id}/reject", {"reason": "Old prices"}, format="json"
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["version_review"] == "rejected"
    assert body["version_reviewed_by"]["role"] == "admin"
    assert body["version_reviewed_at"] is not None
    [record] = records_of(source_id, tenant_a)
    assert record.rejected_reason == "Old prices"


def test_while_waiting_there_is_no_review_yet(tenant_a, login_as):
    source_id = add_website(login_as(tenant_a.owner))

    body = login_as(tenant_a.owner).get(f"{SOURCES}/{source_id}").json()

    assert body["version_review"] is None
    assert body["version_reviewed_by"] is None
    assert body["version_reviewed_at"] is None


def test_an_api_key_is_recorded_as_api_key_without_a_role(tenant_a, api):
    _, key = make_key(tenant_a)

    response = api.post(
        SOURCES,
        {"type": "url", "name": "Help", "url": "https://example.com"},
        format="json",
        HTTP_X_API_KEY=key,
    )

    assert response.status_code == 201, response.content
    assert response.json()["version_added_by"] == {"id": None, "name": "API key", "role": None}


def test_the_list_shows_the_acknowledgement_of_each_source(tenant_a, login_as):
    add_website(login_as(tenant_a.users["knowledge_editor"]))

    items = login_as(tenant_a.owner).get(SOURCES).json()["items"]

    assert items[0]["version_added_by"]["role"] == "knowledge_editor"


def test_a_new_version_has_its_own_acknowledgement(tenant_a, login_as):
    source_id = add_website(login_as(tenant_a.users["knowledge_editor"]))
    owner = login_as(tenant_a.owner)
    owner.post(f"{SOURCES}/{source_id}/approve")
    update_source(tenant_a, source_id, status="ready")

    body = owner.post(f"{SOURCES}/{source_id}/new-version", {}).json()

    assert body["version"] == 2
    assert body["version_added_by"]["role"] == "owner"
    assert body["version_review"] is None  # version 2 waits; version 1 keeps its approval
    first, second = records_of(source_id, tenant_a)
    assert (first.version, first.review, first.added_by_role) == (1, "approved", "knowledge_editor")
    assert (second.version, second.review) == (2, None)


def test_a_learned_answer_is_added_by_the_system_and_approved_by_the_reviewer(tenant_a, login_as):
    candidate = make_candidate(tenant_a)
    admin = tenant_a.users["admin"]

    response = login_as(admin).post(f"/v1/knowledge-candidates/{candidate.id}/approve")

    assert response.status_code == 200, response.content
    with tenant_transaction(tenant_a.tenant.id):
        source = KnowledgeSource.objects.get(type="learned_answer")
    [record] = records_of(source, tenant_a)
    assert (record.added_by_name, record.added_by_role) == ("System", None)
    assert (record.review, record.reviewed_by_name, record.reviewed_by_role) == (
        "approved",
        admin.name,
        "admin",
    )


# ---------------------------------------------------------------------
# Sources from before version records were kept
# ---------------------------------------------------------------------
def test_an_older_source_shows_no_acknowledgement_until_it_is_touched(tenant_a, login_as):
    source = make_source(tenant_a, created_by=tenant_a.owner)  # no record yet

    body = login_as(tenant_a.owner).get(f"{SOURCES}/{source.id}").json()

    assert body["version_added_by"] is None
    assert body["created_by"]["id"] == str(tenant_a.owner.id)  # the dashboard falls back


def test_an_older_source_gets_the_record_of_its_current_version_without_roles(tenant_a, login_as):
    source = make_source(
        tenant_a, created_by=tenant_a.owner, status="ready", approved_by=tenant_a.owner
    )

    [item] = versions_of(login_as(tenant_a.owner), source.id)

    assert item["version"] == 1
    assert item["added_by"] == {
        "id": str(tenant_a.owner.id),
        "name": tenant_a.owner.name,
        "role": None,
    }
    assert item["review"] == "approved"
    assert item["reviewed_by"]["role"] is None


def test_an_older_version_2_has_no_known_adder(tenant_a, login_as):
    source = make_source(tenant_a, created_by=tenant_a.owner, version=2, status="pending")

    [item] = versions_of(login_as(tenant_a.owner), source.id)

    assert item["version"] == 2
    assert item["added_by"] is None


# ---------------------------------------------------------------------
# The version list
# ---------------------------------------------------------------------
def test_versions_are_listed_newest_first_with_which_one_is_used(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    source_id = add_website(owner, "https://example.com/v1")
    owner.post(f"{SOURCES}/{source_id}/approve")
    update_source(tenant_a, source_id, status="ready", active_version=1)
    owner.post(f"{SOURCES}/{source_id}/new-version", {})

    newest, first = versions_of(owner, source_id)

    assert (newest["version"], newest["is_newest"], newest["is_active"]) == (2, True, False)
    assert (first["version"], first["is_newest"], first["is_active"]) == (1, False, True)
    assert first["url"] == "https://example.com/v1"
    assert first["review"] == "approved"
    assert newest["restored_from"] is None


def test_a_viewer_can_see_the_history(tenant_a, login_as):
    source_id = add_website(login_as(tenant_a.owner))

    assert len(versions_of(login_as(tenant_a.users["viewer"]), source_id)) == 1


def test_an_agent_cannot_see_the_history(tenant_a, login_as):
    source_id = add_website(login_as(tenant_a.owner))

    response = login_as(tenant_a.agent).get(f"{SOURCES}/{source_id}/versions")

    assert response.status_code == 403


# ---------------------------------------------------------------------
# Making an older version live again: a request with a reason, approved by owner/admin
# (decision 0027). No new version number; the old version is read again.
# ---------------------------------------------------------------------
def website_with_two_versions(tenant, login_as) -> str:
    owner = login_as(tenant.owner)
    source_id = add_website(owner, "https://example.com/old")
    owner.post(f"{SOURCES}/{source_id}/approve")
    update_source(tenant, source_id, status="ready", active_version=1)
    owner.post(f"{SOURCES}/{source_id}/new-version", {})
    # the address can change while the new version waits for approval
    patched = owner.patch(
        f"{SOURCES}/{source_id}", {"url": "https://example.com/new"}, format="json"
    )
    assert patched.status_code == 200, patched.content
    owner.post(f"{SOURCES}/{source_id}/approve")
    update_source(tenant, source_id, status="ready", active_version=2)
    return source_id


def ask(client, source_id, **body):
    return client.post(f"{SOURCES}/{source_id}/requests", body, format="json")


def ask_restore(client, source_id, version=1, reason="Version 2 has wrong prices"):
    return ask(client, source_id, kind="restore", version=version, reason=reason)


def decide(client, source_id, request_id, verb, **body):
    return client.post(
        f"{SOURCES}/{source_id}/requests/{request_id}/{verb}", body or None, format="json"
    )


def requests_of(source_id, tenant) -> list[KnowledgeSourceRequest]:
    with tenant_transaction(tenant.tenant.id):
        return list(KnowledgeSourceRequest.objects.filter(source_id=source_id))


def test_asking_to_make_an_older_version_live_changes_nothing_yet(tenant_a, login_as, sent_jobs):
    source_id = website_with_two_versions(tenant_a, login_as)
    editor = tenant_a.users["knowledge_editor"]

    response = ask_restore(login_as(editor), source_id)

    assert response.status_code == 201, response.content
    body = response.json()
    assert (body["version"], body["active_version"], body["status"]) == (2, 2, "ready")
    waiting = body["last_request"]
    assert (waiting["kind"], waiting["version"], waiting["state"]) == ("restore", 1, "pending")
    assert waiting["reason"] == "Version 2 has wrong prices"
    assert waiting["requested_by"] == {
        "id": str(editor.id),
        "name": editor.name,
        "role": "knowledge_editor",
    }
    assert waiting["decided_by"] is None
    assert sent_jobs == []


def test_approved_the_older_version_is_read_again_with_its_own_number(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks
):
    source_id = website_with_two_versions(tenant_a, login_as)
    request_id = ask_restore(login_as(tenant_a.users["knowledge_editor"]), source_id).json()[
        "last_request"
    ]["id"]
    admin = tenant_a.users["admin"]

    with django_capture_on_commit_callbacks(execute=True):
        response = decide(login_as(admin), source_id, request_id, "approve")

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["version"] == 1  # no new version
    assert body["status"] == "approved"  # no second approval: it is read again now
    assert body["url"] == "https://example.com/old"
    assert body["active_version"] == 2  # the chatbot keeps version 2 until 1 is ready
    assert body["last_request"]["state"] == "approved"
    assert body["last_request"]["decided_by"]["role"] == "admin"
    assert sent_jobs[0][1]["version"] == 1
    assert len(records_of(source_id, tenant_a)) == 2  # still versions 1 and 2


def test_after_going_back_a_new_version_is_numbered_after_the_highest(
    tenant_a, login_as, django_capture_on_commit_callbacks
):
    source_id = website_with_two_versions(tenant_a, login_as)
    owner = login_as(tenant_a.owner)
    request_id = ask_restore(owner, source_id).json()["last_request"]["id"]
    decide(owner, source_id, request_id, "approve")
    update_source(tenant_a, source_id, status="ready", active_version=1)

    response = owner.post(f"{SOURCES}/{source_id}/new-version", {})

    assert response.status_code == 200, response.content
    assert response.json()["version"] == 3  # not 2: that number is taken
    history = versions_of(owner, source_id)
    assert [item["version"] for item in history] == [3, 2, 1]
    assert history[0]["is_newest"] and not history[2]["is_newest"]


def test_a_rejected_request_changes_nothing_and_says_why(tenant_a, login_as, sent_jobs):
    source_id = website_with_two_versions(tenant_a, login_as)
    request_id = ask_restore(login_as(tenant_a.users["knowledge_editor"]), source_id).json()[
        "last_request"
    ]["id"]

    response = decide(
        login_as(tenant_a.owner), source_id, request_id, "reject", reason="Prices are right"
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["version"], body["status"]) == (2, "ready")
    assert body["last_request"]["state"] == "rejected"
    assert body["last_request"]["decision_note"] == "Prices are right"
    assert body["last_request"]["decided_by"]["role"] == "owner"
    assert sent_jobs == []


def test_a_rejection_needs_a_reason(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)
    request_id = ask_restore(login_as(tenant_a.owner), source_id).json()["last_request"]["id"]

    response = decide(login_as(tenant_a.owner), source_id, request_id, "reject", reason="")

    assert response.status_code == 400


def test_a_request_is_decided_only_once(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)
    owner = login_as(tenant_a.owner)
    request_id = ask_restore(owner, source_id).json()["last_request"]["id"]
    decide(owner, source_id, request_id, "reject", reason="No")

    assert decide(owner, source_id, request_id, "approve").status_code == 409


def test_only_one_request_waits_at_a_time(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)
    owner = login_as(tenant_a.owner)
    ask_restore(owner, source_id)

    second = ask(owner, source_id, kind="delete", reason="Not needed")
    new_version = owner.post(f"{SOURCES}/{source_id}/new-version", {})

    assert second.status_code == 409
    assert new_version.status_code == 409


def test_editors_ask_owners_and_admins_decide(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)
    request_id = ask_restore(login_as(tenant_a.owner), source_id).json()["last_request"]["id"]

    for role in ("knowledge_editor", "viewer", "agent"):
        response = decide(login_as(tenant_a.users[role]), source_id, request_id, "approve")
        assert response.status_code == 403
    for role in ("viewer", "agent"):
        assert ask_restore(login_as(tenant_a.users[role]), source_id).status_code == 403


def test_a_restore_needs_a_reason_and_a_version(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)
    owner = login_as(tenant_a.owner)

    assert ask_restore(owner, source_id, reason="").status_code == 400
    assert ask(owner, source_id, kind="restore", reason="x").status_code == 400


def test_an_older_document_version_is_read_from_its_own_file(
    tenant_a, login_as, files, sent_jobs, django_capture_on_commit_callbacks
):
    owner = login_as(tenant_a.owner)
    source_id = add_document(owner, files.upload(tenant_a, PDF_BYTES, name="guide.pdf"))
    update_source(tenant_a, source_id, status="ready", active_version=1)
    second = files.upload(tenant_a, DOCX_BYTES, storage.DOCX, name="guide v2.docx")
    owner.post(f"{SOURCES}/{source_id}/new-version", {"object_key": second}, format="json")
    update_source(tenant_a, source_id, status="ready", active_version=2)
    request_id = ask_restore(owner, source_id).json()["last_request"]["id"]

    with django_capture_on_commit_callbacks(execute=True):
        response = decide(owner, source_id, request_id, "approve")

    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["version"], body["file_name"], body["content_type"]) == (
        1,
        "guide.pdf",
        storage.PDF,
    )
    row = source_by_id(tenant_a, source_id)
    assert row.object_key.endswith(f"/sources/{source_id}/originals/v1/guide.pdf")
    assert files.read(row.object_key) == PDF_BYTES


def test_a_document_whose_old_file_is_gone_cannot_go_live(tenant_a, login_as, files):
    owner = login_as(tenant_a.owner)
    source_id = add_document(owner, files.upload(tenant_a, PDF_BYTES, name="guide.pdf"))
    update_source(tenant_a, source_id, status="ready", active_version=1)
    owner.post(
        f"{SOURCES}/{source_id}/new-version",
        {"object_key": files.upload(tenant_a, PDF_BYTES, name="guide2.pdf")},
        format="json",
    )
    update_source(tenant_a, source_id, status="ready", active_version=2)
    first = records_of(source_id, tenant_a)[0]
    files.client.delete_object(Bucket=settings.S3_BUCKET, Key=first.object_key)

    response = ask_restore(owner, source_id)

    assert response.status_code == 409
    assert "no longer stored" in error(response)["message"]
    assert requests_of(source_id, tenant_a) == []


def reload_version(tenant, source_id) -> int:
    return source_by_id(tenant, source_id).version


def test_the_live_version_cannot_be_asked_for(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)

    assert ask_restore(login_as(tenant_a.owner), source_id, version=2).status_code == 409


def test_an_unknown_version_is_not_found(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)

    assert ask_restore(login_as(tenant_a.owner), source_id, version=7).status_code == 404


@pytest.mark.parametrize("status", ["pending", "approved", "ingesting", "deleting"])
def test_not_while_a_version_is_in_progress(tenant_a, login_as, status):
    source_id = website_with_two_versions(tenant_a, login_as)
    update_source(tenant_a, source_id, status=status)

    assert ask_restore(login_as(tenant_a.owner), source_id).status_code == 409
    assert reload_version(tenant_a, source_id) == 2


def test_a_learned_answer_has_no_versions_to_restore(tenant_a, login_as):
    source = make_source(
        tenant_a, type="learned_answer", url=None, content="Q: a\nA: b", status="ready"
    )

    assert ask_restore(login_as(tenant_a.owner), source.id).status_code == 409


# ---------------------------------------------------------------------
# Deleting: a request with a reason; afterwards the source stays as "deleted"
# ---------------------------------------------------------------------
def test_a_deleted_source_stays_in_the_list_with_who_asked_why_and_who_approved(
    tenant_a, login_as, worker_as
):
    source = make_source(tenant_a, status="ready", active_version=1)
    editor = tenant_a.users["knowledge_editor"]
    request_id = ask(
        login_as(editor), source.id, kind="delete", reason="Replaced by the new FAQ"
    ).json()["last_request"]["id"]
    decide(login_as(tenant_a.owner), source.id, request_id, "approve")

    worker_as(tenant_a).delete(f"/internal/v1/knowledge-sources/{source.id}")  # worker done

    listed = login_as(tenant_a.users["viewer"]).get(f"{SOURCES}?status=deleted").json()["items"]
    [item] = listed
    assert item["status"] == "deleted"
    assert item["active_version"] is None
    done = item["last_request"]
    assert (done["kind"], done["state"], done["reason"]) == (
        "delete",
        "approved",
        "Replaced by the new FAQ",
    )
    assert done["requested_by"]["role"] == "knowledge_editor"
    assert done["decided_by"]["role"] == "owner"


def test_nothing_more_can_be_done_with_a_deleted_source(tenant_a, login_as):
    source = make_source(tenant_a, status="deleted")
    owner = login_as(tenant_a.owner)

    assert ask(owner, source.id, kind="delete", reason="x").status_code == 409
    assert owner.patch(f"{SOURCES}/{source.id}", {"name": "x"}, format="json").status_code == 409
    assert owner.post(f"{SOURCES}/{source.id}/new-version", {}).status_code == 409
    assert owner.get(f"{SOURCES}/{source.id}/preview").status_code == 409
    assert owner.get(f"{SOURCES}/{source.id}/versions").status_code == 200  # history stays


def test_a_pending_source_can_be_asked_to_be_deleted(tenant_a, login_as):
    source = make_source(tenant_a, status="pending")

    response = ask(login_as(tenant_a.owner), source.id, kind="delete", reason="Wrong site")

    assert response.status_code == 201, response.content


# ---------------------------------------------------------------------
# Previewing an older version
# ---------------------------------------------------------------------
def test_an_older_version_can_be_previewed(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)
    owner = login_as(tenant_a.owner)

    old = owner.get(f"{SOURCES}/{source_id}/preview?version=1")
    newest = owner.get(f"{SOURCES}/{source_id}/preview")

    assert old.status_code == 200, old.content
    assert old.json()["website_url"] == "https://example.com/old"
    assert newest.json()["website_url"] == "https://example.com/new"


@pytest.mark.parametrize(("version", "status"), [("9", 404), ("two", 400)])
def test_a_wrong_version_to_preview(tenant_a, login_as, version, status):
    source_id = website_with_two_versions(tenant_a, login_as)

    response = login_as(tenant_a.owner).get(f"{SOURCES}/{source_id}/preview?version={version}")

    assert response.status_code == status


# ---------------------------------------------------------------------
# Security: other companies and API keys
# ---------------------------------------------------------------------
def test_another_companys_history_and_requests_are_not_found(tenant_a, tenant_b, login_as):
    theirs = website_with_two_versions(tenant_b, login_as)
    their_request = ask_restore(login_as(tenant_b.owner), theirs).json()["last_request"]["id"]
    mine = login_as(tenant_a.owner)

    assert mine.get(f"{SOURCES}/{theirs}/versions").status_code == 404
    assert ask_restore(mine, theirs).status_code == 404
    assert decide(mine, theirs, their_request, "approve").status_code == 404
    assert requests_of(theirs, tenant_b)[0].state == "pending"
    assert mine.get(f"{SOURCES}/{theirs}/preview?version=1").status_code == 404
    assert reload_version(tenant_b, theirs) == 2


def test_version_records_are_protected_by_row_level_security(tenant_a, tenant_b, login_as):
    website_with_two_versions(tenant_b, login_as)

    with tenant_transaction(tenant_a.tenant.id):
        assert KnowledgeSourceVersion.objects.count() == 0
    with tenant_transaction(tenant_b.tenant.id):
        assert KnowledgeSourceVersion.objects.count() == 2


def test_an_api_key_cannot_use_the_history(tenant_a, login_as, api):
    source_id = website_with_two_versions(tenant_a, login_as)
    _, key = make_key(tenant_a)

    listed = api.get(f"{SOURCES}/{source_id}/versions", HTTP_X_API_KEY=key)
    asked = api.post(
        f"{SOURCES}/{source_id}/requests",
        {"kind": "delete", "reason": "x"},
        format="json",
        HTTP_X_API_KEY=key,
    )

    assert listed.status_code == 401
    assert asked.status_code == 401
    assert reload(source_by_id(tenant_a, source_id)).version == 2
