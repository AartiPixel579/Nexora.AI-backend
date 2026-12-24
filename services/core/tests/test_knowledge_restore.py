"""Decision 0034: deleted knowledge can be restored for 30 days, then it is removed for good."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from audit.models import AuditEvent
from knowledge.models import KnowledgeSource, KnowledgeSourceVersion
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import PDF_BYTES, source_by_id, update_source
from tests.test_knowledge_versions import add_document, add_website, ask, decide, error

pytestmark = pytest.mark.django_db

SOURCES = "/v1/knowledge-sources"
INTERNAL = "/internal/v1/knowledge-sources"
DELETE_JOB = "ingestion.delete_source"
PURGE_JOB = "ingestion.purge_source"
INGEST_JOB = "ingestion.ingest_source"


def approve_request(client, source_id, kind, reason="Not needed any more"):
    asked = ask(client, source_id, kind=kind, reason=reason)
    assert asked.status_code == 201, asked.content
    request_id = asked.json()["last_request"]["id"]
    return decide(client, source_id, request_id, "approve")


def live_website(tenant, login_as) -> str:
    owner = login_as(tenant.owner)
    source_id = add_website(owner, "https://example.com/prices")
    owner.post(f"{SOURCES}/{source_id}/approve")
    update_source(tenant, source_id, status="ready", active_version=1, chunk_count=12)
    return source_id


def delete_fully(tenant, login_as, worker_as, source_id):
    """Delete approved, then the worker reports the chunks are gone."""
    owner = login_as(tenant.owner)
    assert approve_request(owner, source_id, "delete").status_code == 200
    assert worker_as(tenant).delete(f"{INTERNAL}/{source_id}").status_code == 204


def body_of(client, source_id) -> dict:
    return client.get(f"{SOURCES}/{source_id}").json()


# ---------------------------------------------------------------------
# Deleting
# ---------------------------------------------------------------------
def test_deleting_then_deleted_with_a_restore_date(
    tenant_a, login_as, worker_as, sent_jobs, django_capture_on_commit_callbacks
):
    source_id = live_website(tenant_a, login_as)
    owner = login_as(tenant_a.owner)

    with django_capture_on_commit_callbacks(execute=True):
        response = approve_request(owner, source_id, "delete")

    body = response.json()
    assert body["status"] == "deleting"
    assert body["can_restore"] is False  # not until the chunks are gone
    deleted_at = timezone.datetime.fromisoformat(body["deleted_at"])
    removed_after = timezone.datetime.fromisoformat(body["removed_after"])
    assert removed_after - deleted_at == timedelta(days=30)
    assert [job[0] for job in sent_jobs] == [DELETE_JOB]

    worker_as(tenant_a).delete(f"{INTERNAL}/{source_id}")

    body = body_of(owner, source_id)
    assert (body["status"], body["can_restore"], body["active_version"]) == ("deleted", True, None)


def test_the_restore_time_follows_the_setting(tenant_a, login_as, settings):
    settings.KNOWLEDGE_RESTORE_DAYS = 7
    source_id = live_website(tenant_a, login_as)

    body = approve_request(login_as(tenant_a.owner), source_id, "delete").json()

    span = timezone.datetime.fromisoformat(body["removed_after"]) - timezone.datetime.fromisoformat(
        body["deleted_at"]
    )
    assert span == timedelta(days=7)


# ---------------------------------------------------------------------
# Restoring
# ---------------------------------------------------------------------
def test_editors_ask_to_restore_and_owners_approve(
    tenant_a, login_as, worker_as, sent_jobs, django_capture_on_commit_callbacks
):
    source_id = live_website(tenant_a, login_as)
    delete_fully(tenant_a, login_as, worker_as, source_id)
    editor = login_as(tenant_a.users["knowledge_editor"])

    asked = ask(editor, source_id, kind="undelete", reason="We still sell these")
    assert asked.status_code == 201, asked.content
    request_id = asked.json()["last_request"]["id"]
    assert decide(editor, source_id, request_id, "approve").status_code == 403
    assert body_of(editor, source_id)["status"] == "deleted"  # nothing changes yet

    sent_jobs.clear()
    with django_capture_on_commit_callbacks(execute=True):
        response = decide(login_as(tenant_a.owner), source_id, request_id, "approve")

    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["status"], body["version"], body["url"]) == (
        "approved",
        2,
        "https://example.com/prices",
    )
    assert (body["deleted_at"], body["removed_after"], body["can_restore"]) == (None, None, False)
    assert sent_jobs == [
        (
            INGEST_JOB,
            {"tenant_id": str(tenant_a.tenant.id), "source_id": source_id, "version": 2},
            "ingestion-priority",
        )
    ]
    with tenant_transaction(tenant_a.tenant.id):
        record = KnowledgeSourceVersion.objects.get(source_id=source_id, version=2)
        assert (record.restored_from, record.added_by_name, record.review) == (
            1,
            tenant_a.users["knowledge_editor"].name,
            "approved",
        )
        assert AuditEvent.objects.filter(action="knowledge_source.undeleted").count() == 1


def test_the_version_that_was_live_comes_back_not_a_newer_one_in_progress(
    tenant_a, login_as, worker_as, sent_jobs
):
    source_id = live_website(tenant_a, login_as)
    owner = login_as(tenant_a.owner)
    owner.post(f"{SOURCES}/{source_id}/new-version", {})
    owner.patch(f"{SOURCES}/{source_id}", {"url": "https://example.com/broken"}, format="json")
    delete_fully(tenant_a, login_as, worker_as, source_id)  # v2 waited, v1 was live

    body = approve_request(owner, source_id, "undelete").json()

    assert (body["version"], body["url"], body["status"]) == (
        3,
        "https://example.com/prices",
        "approved",
    )


def test_a_source_never_approved_goes_back_to_waiting(tenant_a, login_as, worker_as, sent_jobs):
    owner = login_as(tenant_a.owner)
    source_id = add_website(owner, "https://example.com/draft")
    delete_fully(tenant_a, login_as, worker_as, source_id)
    sent_jobs.clear()

    body = approve_request(owner, source_id, "undelete").json()

    assert (body["status"], body["version"]) == ("pending", 2)
    assert body["approved_by"] is None
    assert [job[0] for job in sent_jobs] == []  # read only once approved


def test_a_document_is_read_again_from_its_kept_file(
    tenant_a, login_as, worker_as, files, sent_jobs
):
    owner = login_as(tenant_a.owner)
    key = files.upload(tenant_a, PDF_BYTES, name="guide.pdf")
    source_id = add_document(owner, key)
    owner.post(f"{SOURCES}/{source_id}/approve")
    update_source(tenant_a, source_id, status="ready", active_version=1)
    delete_fully(tenant_a, login_as, worker_as, source_id)

    body = approve_request(owner, source_id, "undelete").json()

    assert (body["status"], body["version"], body["file_name"]) == ("approved", 2, "guide.pdf")
    kept = source_by_id(tenant_a, source_id).object_key
    assert kept.endswith(f"/sources/{source_id}/originals/v1/guide.pdf")
    assert files.read(kept) == PDF_BYTES


def test_a_document_whose_file_is_gone_cannot_be_restored(
    tenant_a, login_as, worker_as, files, settings
):
    owner = login_as(tenant_a.owner)
    key = files.upload(tenant_a, PDF_BYTES, name="guide.pdf")
    source_id = add_document(owner, key)
    owner.post(f"{SOURCES}/{source_id}/approve")
    update_source(tenant_a, source_id, status="ready", active_version=1)
    delete_fully(tenant_a, login_as, worker_as, source_id)
    kept = source_by_id(tenant_a, source_id).object_key
    files.client.delete_object(Bucket=settings.S3_BUCKET, Key=kept)

    response = ask(owner, source_id, kind="undelete", reason="Back please")

    assert response.status_code == 409
    assert "no longer stored" in error(response)["message"]


def test_not_while_it_is_still_being_deleted(tenant_a, login_as):
    source_id = live_website(tenant_a, login_as)
    owner = login_as(tenant_a.owner)
    approve_request(owner, source_id, "delete")

    response = ask(owner, source_id, kind="undelete", reason="Too fast")

    assert response.status_code == 409
    assert "still being deleted" in error(response)["message"]


def test_not_after_the_restore_time(tenant_a, login_as, worker_as):
    source_id = live_website(tenant_a, login_as)
    delete_fully(tenant_a, login_as, worker_as, source_id)
    update_source(tenant_a, source_id, removed_after=timezone.now() - timedelta(minutes=1))
    owner = login_as(tenant_a.owner)

    assert body_of(owner, source_id)["can_restore"] is False
    response = ask(owner, source_id, kind="undelete", reason="Too late")
    assert response.status_code == 409
    assert "no longer be restored" in error(response)["message"]


def test_sources_deleted_before_0034_cannot_be_restored(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    source_id = add_website(owner)
    update_source(tenant_a, source_id, status="deleted")  # files were removed back then

    assert body_of(owner, source_id)["can_restore"] is False
    assert ask(owner, source_id, kind="undelete", reason="x").status_code == 409


def test_only_deleted_sources_can_be_restored(tenant_a, login_as):
    source_id = live_website(tenant_a, login_as)

    response = ask(login_as(tenant_a.owner), source_id, kind="undelete", reason="x")

    assert response.status_code == 409
    assert "Only deleted sources" in error(response)["message"]


# ---------------------------------------------------------------------
# Removing for good (daily job + worker)
# ---------------------------------------------------------------------
def run_daily(*args) -> str:
    out = StringIO()
    call_command("remove_deleted_sources", *args, stdout=out)
    return out.getvalue()


def test_the_daily_job_queues_only_sources_whose_time_is_over(
    tenant_a, tenant_b, login_as, worker_as, sent_jobs, django_capture_on_commit_callbacks
):
    due = live_website(tenant_a, login_as)
    kept = live_website(tenant_a, login_as)
    other = live_website(tenant_b, login_as)
    for tenant, source_id in ((tenant_a, due), (tenant_a, kept), (tenant_b, other)):
        delete_fully(tenant, login_as, worker_as, source_id)
    past = timezone.now() - timedelta(days=1)
    update_source(tenant_a, due, removed_after=past)
    update_source(tenant_b, other, removed_after=past)
    sent_jobs.clear()

    with django_capture_on_commit_callbacks(execute=True):
        output = run_daily()

    purged = {
        (job[1]["tenant_id"], job[1]["source_id"]) for job in sent_jobs if job[0] == PURGE_JOB
    }
    assert purged == {(str(tenant_a.tenant.id), due), (str(tenant_b.tenant.id), other)}
    assert "2 source(s) queued" in output


def test_the_dry_run_changes_nothing(tenant_a, login_as, worker_as, sent_jobs):
    source_id = live_website(tenant_a, login_as)
    delete_fully(tenant_a, login_as, worker_as, source_id)
    update_source(tenant_a, source_id, removed_after=timezone.now() - timedelta(days=1))
    sent_jobs.clear()

    output = run_daily("--dry-run")

    assert sent_jobs == []
    assert "Would remove" in output


def test_older_deleted_sources_get_a_removal_date_first(tenant_a, login_as, sent_jobs):
    source_id = add_website(login_as(tenant_a.owner))
    update_source(tenant_a, source_id, status="deleted")

    run_daily()

    removed_after = source_by_id(tenant_a, source_id).removed_after
    assert timedelta(days=29) < removed_after - timezone.now() <= timedelta(days=30)
    assert [job for job in sent_jobs if job[0] == PURGE_JOB] == []


def test_the_worker_removes_the_row_only_after_the_restore_time(tenant_a, login_as, worker_as):
    source_id = live_website(tenant_a, login_as)
    delete_fully(tenant_a, login_as, worker_as, source_id)
    worker = worker_as(tenant_a)

    early = worker.post(f"{INTERNAL}/{source_id}/purged")
    assert early.status_code == 409
    assert source_by_id(tenant_a, source_id) is not None

    update_source(tenant_a, source_id, removed_after=timezone.now() - timedelta(seconds=1))
    assert worker.post(f"{INTERNAL}/{source_id}/purged").status_code == 204

    assert source_by_id(tenant_a, source_id) is None
    with tenant_transaction(tenant_a.tenant.id):
        assert not KnowledgeSourceVersion.objects.filter(source_id=source_id).exists()
        event = AuditEvent.objects.get(action="knowledge_source.removed")
        assert event.metadata["type"] == "url"
    assert worker.post(f"{INTERNAL}/{source_id}/purged").status_code == 404


def test_a_restored_source_is_never_removed(tenant_a, login_as, worker_as, sent_jobs):
    source_id = live_website(tenant_a, login_as)
    delete_fully(tenant_a, login_as, worker_as, source_id)
    approve_request(login_as(tenant_a.owner), source_id, "undelete")
    update_source(tenant_a, source_id, removed_after=timezone.now() - timedelta(days=1))

    assert worker_as(tenant_a).post(f"{INTERNAL}/{source_id}/purged").status_code == 409
    assert source_by_id(tenant_a, source_id).status == KnowledgeSource.Status.APPROVED


def test_only_the_ingestion_worker_may_remove(tenant_a, login_as, worker_as):
    source_id = live_website(tenant_a, login_as)

    assert login_as(tenant_a.owner).post(f"{INTERNAL}/{source_id}/purged").status_code in (401, 403)
    assert (
        worker_as(tenant_a, service="chat-service")
        .post(f"{INTERNAL}/{source_id}/purged")
        .status_code
        == 403
    )


# ---------------------------------------------------------------------
# Messages in the bell
# ---------------------------------------------------------------------
def bell(client) -> list[dict]:
    return client.get("/v1/notifications").json()["items"]


def test_the_person_who_asked_learns_until_when_it_can_be_restored(tenant_a, login_as, worker_as):
    source_id = live_website(tenant_a, login_as)
    editor = login_as(tenant_a.users["knowledge_editor"])
    request_id = ask(editor, source_id, kind="delete", reason="Old").json()["last_request"]["id"]
    decide(login_as(tenant_a.owner), source_id, request_id, "approve")

    texts = [item["text"] for item in bell(editor) if item["kind"] == "request_approved"]

    assert len(texts) == 1
    assert "It can be restored until" in texts[0]
    assert "removed permanently" in texts[0]


def test_a_reminder_comes_3_days_before_removal(tenant_a, login_as, worker_as):
    source_id = live_website(tenant_a, login_as)
    editor = login_as(tenant_a.users["knowledge_editor"])
    request_id = ask(editor, source_id, kind="delete", reason="Old").json()["last_request"]["id"]
    decide(login_as(tenant_a.owner), source_id, request_id, "approve")
    worker_as(tenant_a).delete(f"{INTERNAL}/{source_id}")

    def reminders(client):
        return [item for item in bell(client) if item["kind"] == "source_removal_soon"]

    assert reminders(login_as(tenant_a.owner)) == []  # 30 days ahead: not yet

    update_source(tenant_a, source_id, removed_after=timezone.now() + timedelta(days=2))

    owner_items = reminders(login_as(tenant_a.owner))
    assert len(owner_items) == 1
    assert "will be removed permanently on" in owner_items[0]["text"]
    assert owner_items[0]["link"] == "/knowledge?status=deleted"
    assert len(reminders(editor)) == 1  # they asked for the delete
    assert reminders(login_as(tenant_a.users["viewer"])) == []
