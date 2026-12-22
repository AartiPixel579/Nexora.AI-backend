"""Version history of knowledge sources, with the acknowledgement of each version.

Who added a version and who approved or rejected it are kept with the name and role they had
at that moment (decision A, 22 Dec 2026), and an older version can be used again: it becomes
a NEW version that an owner or admin must approve again (decision B).
"""

import pytest

from accounts.models import User
from knowledge import storage
from knowledge.models import KnowledgeSource, KnowledgeSourceVersion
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


def restore(client, source_id, version):
    return client.post(f"{SOURCES}/{source_id}/versions/{version}/restore")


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
# Using an older version again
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


def test_an_older_website_version_becomes_a_new_version_waiting_for_approval(
    tenant_a, login_as, sent_jobs
):
    source_id = website_with_two_versions(tenant_a, login_as)
    editor = tenant_a.users["knowledge_editor"]

    response = restore(login_as(editor), source_id, 1)

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["version"] == 3
    assert body["status"] == "pending"
    assert body["url"] == "https://example.com/old"
    assert body["active_version"] == 2  # the chatbot keeps version 2 until 3 is ready
    assert body["approved_by"] is None and body["chunk_count"] is None
    assert body["version_added_by"]["role"] == "knowledge_editor"
    assert body["version_review"] is None
    newest = versions_of(login_as(tenant_a.owner), source_id)[0]
    assert newest["restored_from"] == 1
    assert sent_jobs == []  # nothing is read until an owner or admin approves


def test_the_restored_version_must_be_approved_again(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks
):
    source_id = website_with_two_versions(tenant_a, login_as)
    restore(login_as(tenant_a.users["knowledge_editor"]), source_id, 1)

    editor_try = login_as(tenant_a.users["knowledge_editor"]).post(f"{SOURCES}/{source_id}/approve")
    assert editor_try.status_code == 403

    with django_capture_on_commit_callbacks(execute=True):
        approved = login_as(tenant_a.users["admin"]).post(f"{SOURCES}/{source_id}/approve")
    assert approved.status_code == 200
    assert approved.json()["version_reviewed_by"]["role"] == "admin"
    assert sent_jobs[0][1]["version"] == 3


def test_an_older_document_version_gets_its_own_copy_of_the_file(tenant_a, login_as, files):
    owner = login_as(tenant_a.owner)
    source_id = add_document(owner, files.upload(tenant_a, PDF_BYTES, name="guide.pdf"))
    update_source(tenant_a, source_id, status="ready")
    second = files.upload(tenant_a, DOCX_BYTES, storage.DOCX, name="guide v2.docx")
    owner.post(f"{SOURCES}/{source_id}/new-version", {"object_key": second}, format="json")
    update_source(tenant_a, source_id, status="ready")

    response = restore(owner, source_id, 1)

    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["version"], body["file_name"], body["content_type"]) == (
        3,
        "guide.pdf",
        storage.PDF,
    )
    row = source_by_id(tenant_a, source_id)
    assert row.object_key.endswith(f"/sources/{source_id}/originals/v3/guide.pdf")
    assert files.read(row.object_key) == PDF_BYTES
    first = records_of(source_id, tenant_a)[0]
    assert files.exists(first.object_key)  # version 1's own file stays


def test_a_document_whose_old_file_is_gone_cannot_be_restored(tenant_a, login_as, files):
    owner = login_as(tenant_a.owner)
    source_id = add_document(owner, files.upload(tenant_a, PDF_BYTES, name="guide.pdf"))
    update_source(tenant_a, source_id, status="ready")
    owner.post(
        f"{SOURCES}/{source_id}/new-version",
        {"object_key": files.upload(tenant_a, PDF_BYTES, name="guide2.pdf")},
        format="json",
    )
    update_source(tenant_a, source_id, status="ready")
    first = records_of(source_id, tenant_a)[0]
    files.client.delete_object(Bucket=files_bucket(), Key=first.object_key)

    response = restore(owner, source_id, 1)

    assert response.status_code == 409
    assert "no longer stored" in error(response)["message"]
    assert reload_version(tenant_a, source_id) == 2  # nothing changed


def files_bucket():
    from django.conf import settings

    return settings.S3_BUCKET


def reload_version(tenant, source_id) -> int:
    return source_by_id(tenant, source_id).version


def test_the_newest_version_cannot_be_restored(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)

    response = restore(login_as(tenant_a.owner), source_id, 2)

    assert response.status_code == 409


def test_an_unknown_version_is_not_found(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)

    response = restore(login_as(tenant_a.owner), source_id, 7)

    assert response.status_code == 404


@pytest.mark.parametrize("status", ["pending", "approved", "ingesting", "deleting"])
def test_not_while_a_version_is_in_progress(tenant_a, login_as, status):
    source_id = website_with_two_versions(tenant_a, login_as)
    update_source(tenant_a, source_id, status=status)

    response = restore(login_as(tenant_a.owner), source_id, 1)

    assert response.status_code == 409
    assert reload_version(tenant_a, source_id) == 2


def test_a_learned_answer_has_no_versions_to_restore(tenant_a, login_as):
    source = make_source(
        tenant_a, type="learned_answer", url=None, content="Q: a\nA: b", status="ready"
    )

    response = restore(login_as(tenant_a.owner), source.id, 1)

    assert response.status_code == 409


def test_a_viewer_or_agent_cannot_restore(tenant_a, login_as):
    source_id = website_with_two_versions(tenant_a, login_as)

    for role in ("viewer", "agent"):
        response = restore(login_as(tenant_a.users[role]), source_id, 1)
        assert response.status_code == 403
    assert reload_version(tenant_a, source_id) == 2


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
def test_another_companys_history_is_not_found(tenant_a, tenant_b, login_as):
    theirs = website_with_two_versions(tenant_b, login_as)
    mine = login_as(tenant_a.owner)

    assert mine.get(f"{SOURCES}/{theirs}/versions").status_code == 404
    assert restore(mine, theirs, 1).status_code == 404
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
    restored = api.post(f"{SOURCES}/{source_id}/versions/1/restore", HTTP_X_API_KEY=key)

    assert listed.status_code == 401
    assert restored.status_code == 401
    assert reload(source_by_id(tenant_a, source_id)).version == 2
