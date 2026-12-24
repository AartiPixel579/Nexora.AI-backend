"""Internal endpoints for the ingestion worker (B13 <-> B14).

The calls look exactly like the worker's (services/ingestion_worker/ingestion/core_client.py):
a service token from "ingestion-worker" for "core-service", carrying the tenant.
Also the worker side of B13's "Done when": a source that was never approved can
never be moved to ingesting / ready.
"""

import urllib.request

import pytest

from knowledge import storage
from tests.conftest import PDF_BYTES, make_source, reload

pytestmark = pytest.mark.django_db

INTERNAL = "/internal/v1/knowledge-sources"


def status_update(client, source, **body):
    return client.patch(f"{INTERNAL}/{source.id}/status", body, format="json")


# ---------------------------------------------------------------------
# Who may call
# ---------------------------------------------------------------------
def test_without_a_service_token_it_is_401(api, tenant_a):
    source = make_source(tenant_a)

    response = api.get(f"{INTERNAL}/{source.id}")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


def test_a_dashboard_login_is_not_accepted(tenant_a, login_as):
    source = make_source(tenant_a)

    response = login_as(tenant_a.owner).get(f"{INTERNAL}/{source.id}")

    assert response.status_code == 401


def test_an_invalid_service_token_is_401(api, tenant_a):
    source = make_source(tenant_a)
    api.credentials(HTTP_X_SERVICE_TOKEN="not-a-token")

    assert api.get(f"{INTERNAL}/{source.id}").status_code == 401


def test_other_services_may_not_call(tenant_a, worker_as):
    source = make_source(tenant_a)

    response = worker_as(tenant_a, service="chat-service").get(f"{INTERNAL}/{source.id}")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


def test_a_token_without_a_tenant_is_refused(tenant_a, worker_as):
    source = make_source(tenant_a)

    assert worker_as(None).get(f"{INTERNAL}/{source.id}").status_code == 403


def test_the_token_only_reaches_its_own_tenant(tenant_a, tenant_b, worker_as):
    source_of_b = make_source(tenant_b, status="approved")
    worker = worker_as(tenant_a)

    assert worker.get(f"{INTERNAL}/{source_of_b.id}").status_code == 404
    assert status_update(worker, source_of_b, version=1, status="ingesting").status_code == 404
    assert worker.delete(f"{INTERNAL}/{source_of_b.id}").status_code == 404
    assert reload(source_of_b).status == "approved"


# ---------------------------------------------------------------------
# GET: everything needed to ingest
# ---------------------------------------------------------------------
def test_a_website_comes_with_the_crawl_limits(tenant_a, worker_as):
    source = make_source(tenant_a, status="approved")

    response = worker_as(tenant_a).get(f"{INTERNAL}/{source.id}")

    assert response.status_code == 200
    body = response.json()
    assert body["url"] == "https://example.com/help"
    assert body["crawl"] == {"max_pages": 200, "max_depth": 10, "website_file_pages": 20}
    assert body["object_key"] is None
    assert body["download_url"] is None
    assert body["content"] is None


def test_a_document_comes_with_a_working_download_link(tenant_a, login_as, worker_as, files):
    key = files.upload(tenant_a, PDF_BYTES)
    created = login_as(tenant_a.owner).post(
        "/v1/knowledge-sources", {"type": "file", "name": "Guide", "object_key": key}
    )
    source_id = created.json()["id"]

    body = worker_as(tenant_a).get(f"{INTERNAL}/{source_id}").json()

    assert body["object_key"].endswith(f"/sources/{source_id}/originals/v1/guide.pdf")
    assert body["crawl"] is None
    with urllib.request.urlopen(body["download_url"], timeout=10) as download:
        assert download.read() == PDF_BYTES


def test_a_learned_answer_comes_with_its_content(tenant_a, worker_as):
    content = {"question": "Do you ship to Pune?", "answer": "Yes, in 3 days."}
    source = make_source(tenant_a, type="learned_answer", url=None, content=content)

    body = worker_as(tenant_a).get(f"{INTERNAL}/{source.id}").json()

    assert body["content"] == content
    assert body["crawl"] is None


def test_the_internal_response_has_every_field_of_the_contract(tenant_a, worker_as):
    source = make_source(tenant_a)

    body = worker_as(tenant_a).get(f"{INTERNAL}/{source.id}").json()

    assert {"object_key", "download_url", "content", "crawl", "status", "version"} <= set(body)
    assert len(body) == 34  # the 30 public fields + 4 internal ones


# ---------------------------------------------------------------------
# PATCH status: the worker reports progress
# ---------------------------------------------------------------------
def test_the_normal_progress_approved_ingesting_ready(tenant_a, worker_as):
    source = make_source(tenant_a, status="approved")
    worker = worker_as(tenant_a)

    ingesting = status_update(worker, source, version=1, status="ingesting")
    again = status_update(worker, source, version=1, status="ingesting")  # job ran twice
    ready = status_update(worker, source, version=1, status="ready", chunk_count=42)

    assert ingesting.status_code == 200
    assert again.status_code == 200
    assert ready.status_code == 200, ready.content
    body = ready.json()
    assert body["status"] == "ready"
    assert body["active_version"] == 1
    assert body["chunk_count"] == 42
    assert body["last_ingested_at"] is not None


def test_ready_needs_the_chunk_count(tenant_a, worker_as):
    source = make_source(tenant_a, status="ingesting")

    response = status_update(worker_as(tenant_a), source, version=1, status="ready")

    assert response.status_code == 400
    assert reload(source).status == "ingesting"


def test_failed_keeps_the_previous_version_active(tenant_a, worker_as):
    source = make_source(tenant_a, status="ingesting", version=2, active_version=1, chunk_count=9)

    response = status_update(
        worker_as(tenant_a),
        source,
        version=2,
        status="failed",
        status_detail="The website could not be reached.",
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert body["status_detail"] == "The website could not be reached."
    assert body["active_version"] == 1  # the chatbot still answers from version 1
    assert body["chunk_count"] == 9


def test_failed_without_a_reason_gets_a_plain_one(tenant_a, worker_as):
    source = make_source(tenant_a, status="approved")

    response = status_update(worker_as(tenant_a), source, version=1, status="failed")

    assert response.json()["status_detail"] == "The source could not be read."


def test_an_update_about_an_older_version_is_refused(tenant_a, worker_as):
    source = make_source(tenant_a, status="approved", version=3, active_version=2)

    response = status_update(worker_as(tenant_a), source, version=2, status="ready", chunk_count=1)

    assert response.status_code == 409
    assert reload(source).active_version == 2


@pytest.mark.parametrize("status", ["pending", "rejected"])
@pytest.mark.parametrize("new_status", ["ingesting", "ready", "failed"])
def test_a_source_that_was_never_approved_is_never_ingested(
    tenant_a, worker_as, status, new_status
):
    source = make_source(tenant_a, status=status)

    response = status_update(
        worker_as(tenant_a), source, version=1, status=new_status, chunk_count=1
    )

    assert response.status_code == 409
    assert reload(source).status == status
    assert reload(source).active_version is None


# (a late "ingesting" after "ready" is ignored with 200: tests/test_knowledge_fast_first.py)
@pytest.mark.parametrize("status", ["failed", "deleting"])
def test_a_finished_or_deleted_source_does_not_go_back_to_ingesting(tenant_a, worker_as, status):
    source = make_source(tenant_a, status=status)

    response = status_update(worker_as(tenant_a), source, version=1, status="ingesting")

    assert response.status_code == 409
    assert reload(source).status == status


@pytest.mark.parametrize(
    "body",
    [
        {"status": "ready", "chunk_count": 1},
        {"version": 1, "status": "pending"},
        {"version": 1, "status": "approved"},
        {"version": 0, "status": "ingesting"},
        {"version": 1, "status": "ready", "chunk_count": -1},
    ],
)
def test_status_updates_are_checked(tenant_a, worker_as, body):
    source = make_source(tenant_a, status="approved")

    response = worker_as(tenant_a).patch(f"{INTERNAL}/{source.id}/status", body, format="json")

    assert response.status_code == 400


# ---------------------------------------------------------------------
# DELETE: remove the row once files and chunks are gone
# ---------------------------------------------------------------------
def test_after_the_worker_deleted_everything_the_source_stays_as_deleted(tenant_a, worker_as):
    source = make_source(tenant_a, status="deleting", active_version=1, chunk_count=40)
    worker = worker_as(tenant_a)

    assert worker.delete(f"{INTERNAL}/{source.id}").status_code == 204
    row = reload(source)
    assert row is not None  # kept: the list shows who asked, why and who approved (0027)
    assert (row.status, row.active_version, row.chunk_count) == ("deleted", None, None)
    assert worker.delete(f"{INTERNAL}/{source.id}").status_code == 409  # already deleted


@pytest.mark.parametrize("status", ["pending", "approved", "ingesting", "ready"])
def test_a_source_that_is_not_being_deleted_stays(tenant_a, worker_as, status):
    source = make_source(tenant_a, status=status)

    response = worker_as(tenant_a).delete(f"{INTERNAL}/{source.id}")

    assert response.status_code == 409
    assert reload(source) is not None


def test_storage_layout_matches_the_workers(tenant_a):
    # The worker deletes everything under tenants/{tenant}/sources/{source}/ (B14)
    key = storage.original_key(tenant_a.tenant.id, "abc", 3, "guide.pdf")

    assert key == f"tenants/{tenant_a.tenant.id}/sources/abc/originals/v3/guide.pdf"
