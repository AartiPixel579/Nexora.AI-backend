"""Fast-first ingestion in core (decision 0015; contract docs/openapi/core.yaml).

- The worker's status updates: partially_ready, page counters that only grow, late updates
  that would move a source backwards are ignored (200), the active_version rule.
- A new version from partially_ready; the counters start again.
- The priority queue for a tenant's first uploads.
- The view knowledge_active_versions that chat-service's retrieval (B20) reads.
"""

import pytest
from django.conf import settings
from django.db import IntegrityError, connection, transaction

from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_source, reload

pytestmark = pytest.mark.django_db

INTERNAL = "/internal/v1/knowledge-sources"
SOURCES = "/v1/knowledge-sources"
INGEST = "ingestion.ingest_source"


def status_update(client, source, **body):
    return client.patch(f"{INTERNAL}/{source.id}/status", body, format="json")


def counters(source):
    source = reload(source)
    return (source.pages_total, source.pages_ready, source.pages_failed, source.chunk_count)


# ---------------------------------------------------------------------
# Status updates from the worker
# ---------------------------------------------------------------------
def test_a_first_upload_is_searchable_page_by_page(tenant_a, worker_as):
    source = make_source(tenant_a, status="approved")
    worker = worker_as(tenant_a)

    status_update(worker, source, version=1, status="ingesting")
    first = status_update(
        worker, source, version=1, status="partially_ready",
        pages_total=10, pages_ready=3, chunk_count=20,
    )  # fmt: skip
    more = status_update(
        worker, source, version=1, status="partially_ready",
        pages_total=10, pages_ready=7, chunk_count=50,
    )  # fmt: skip
    done = status_update(
        worker, source, version=1, status="ready",
        pages_total=10, pages_ready=9, pages_failed=1, chunk_count=60,
        status_detail="Page 4 could not be read.",
    )  # fmt: skip

    assert first.status_code == 200, first.content
    assert first.json()["status"] == "partially_ready"
    assert first.json()["active_version"] == 1  # answers from the first pages already
    assert first.json()["last_ingested_at"] is None
    assert (more.json()["pages_ready"], more.json()["chunk_count"]) == (7, 50)
    body = done.json()
    assert body["status"] == "ready"
    assert body["active_version"] == 1
    assert (body["pages_total"], body["pages_ready"], body["pages_failed"]) == (10, 9, 1)
    assert body["chunk_count"] == 60
    assert body["status_detail"] == "Page 4 could not be read."
    assert body["last_ingested_at"] is not None


def test_a_new_version_takes_over_only_when_it_is_ready(tenant_a, worker_as):
    source = make_source(tenant_a, status="ingesting", version=2, active_version=1)
    worker = worker_as(tenant_a)

    partly = status_update(
        worker, source, version=2, status="partially_ready", pages_total=4, pages_ready=1
    )
    assert partly.json()["active_version"] == 1  # the complete old version meanwhile

    ready = status_update(worker, source, version=2, status="ready", chunk_count=8)
    assert ready.json()["active_version"] == 2


def test_a_version_after_a_failed_first_one_counts_as_a_first_upload(tenant_a, worker_as):
    source = make_source(tenant_a, status="ingesting", version=2, active_version=None)

    response = status_update(
        worker_as(tenant_a), source, version=2, status="partially_ready",
        pages_total=4, pages_ready=1,
    )  # fmt: skip

    assert response.json()["active_version"] == 2


@pytest.mark.parametrize(
    "current, late",
    [
        ("partially_ready", "ingesting"),
        ("partially_ready", "failed"),
        ("ready", "ingesting"),
        ("ready", "partially_ready"),
        ("ready", "failed"),
    ],
)
def test_late_updates_never_move_a_source_backwards(tenant_a, worker_as, current, late):
    source = make_source(
        tenant_a, status=current, active_version=1, chunk_count=5, pages_total=5,
        pages_ready=5, status_detail="kept",
    )  # fmt: skip
    body = {"version": 1, "status": late, "status_detail": "late"}
    if late == "partially_ready":
        body.update(pages_total=5, pages_ready=1)

    response = worker_as(tenant_a).patch(f"{INTERNAL}/{source.id}/status", body, format="json")

    assert response.status_code == 200, response.content  # the worker just carries on
    row = reload(source)
    assert (row.status, row.status_detail, row.active_version) == (current, "kept", 1)
    assert counters(source) == (5, 5, None, 5)


def test_counters_only_grow(tenant_a, worker_as):
    source = make_source(
        tenant_a, status="partially_ready", active_version=1, pages_total=10, pages_ready=6,
        chunk_count=40,
    )  # fmt: skip

    # A batch that finished earlier arrives late, with smaller numbers
    response = status_update(
        worker_as(tenant_a), source, version=1, status="partially_ready",
        pages_total=10, pages_ready=4, pages_failed=1, chunk_count=25,
    )  # fmt: skip

    assert response.status_code == 200
    assert counters(source) == (10, 6, 1, 40)


def test_ready_again_keeps_the_highest_counters(tenant_a, worker_as):
    source = make_source(tenant_a, status="ready", active_version=1, chunk_count=30)

    response = status_update(worker_as(tenant_a), source, version=1, status="ready", chunk_count=12)

    assert response.status_code == 200  # the same job ran twice
    assert reload(source).chunk_count == 30


@pytest.mark.parametrize(
    "extra",
    [
        {},  # no counters at all
        {"pages_total": 10},  # no searchable page yet
        {"pages_total": 10, "pages_ready": 0},
        {"pages_ready": 3},  # no total
    ],
)
def test_partially_ready_needs_a_searchable_page(tenant_a, worker_as, extra):
    source = make_source(tenant_a, status="ingesting")

    response = status_update(
        worker_as(tenant_a), source, version=1, status="partially_ready", **extra
    )

    assert response.status_code == 400
    assert reload(source).status == "ingesting"


def test_more_pages_than_the_total_is_refused(tenant_a, worker_as):
    source = make_source(tenant_a, status="ingesting")

    response = status_update(
        worker_as(tenant_a), source, version=1, status="partially_ready",
        pages_total=5, pages_ready=4, pages_failed=2,
    )  # fmt: skip

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"
    assert reload(source).status == "ingesting"


def test_the_total_is_checked_against_the_stored_counters_too(tenant_a, worker_as):
    source = make_source(
        tenant_a, status="partially_ready", active_version=1, pages_total=10, pages_ready=8,
        pages_failed=2,
    )  # fmt: skip

    # 9 searchable + the 2 unreadable pages already reported = 11 > 10
    response = status_update(
        worker_as(tenant_a), source, version=1, status="partially_ready",
        pages_total=10, pages_ready=9,
    )  # fmt: skip

    assert response.status_code == 400
    assert counters(source) == (10, 8, 2, None)


def test_an_older_version_is_still_refused(tenant_a, worker_as):
    source = make_source(tenant_a, status="partially_ready", version=2, active_version=2)

    response = status_update(
        worker_as(tenant_a), source, version=1, status="partially_ready",
        pages_total=3, pages_ready=3,
    )  # fmt: skip

    assert response.status_code == 409


@pytest.mark.parametrize("status", ["pending", "rejected", "failed", "deleting"])
def test_partially_ready_only_while_being_read(tenant_a, worker_as, status):
    source = make_source(tenant_a, status=status)

    response = status_update(
        worker_as(tenant_a), source, version=1, status="partially_ready",
        pages_total=3, pages_ready=1,
    )  # fmt: skip

    assert response.status_code == 409
    assert reload(source).status == status
    assert reload(source).active_version is None


def test_a_docx_file_has_no_page_counters(tenant_a, worker_as):
    source = make_source(tenant_a, type="file", url=None, object_key="k", status="ingesting")

    body = status_update(worker_as(tenant_a), source, version=1, status="ready", chunk_count=7)

    assert body.json()["pages_total"] is None
    assert body.json()["pages_ready"] is None
    assert body.json()["pages_failed"] is None


def test_the_database_refuses_more_pages_than_the_total(tenant_a):
    with pytest.raises(IntegrityError), transaction.atomic():
        make_source(tenant_a, pages_total=3, pages_ready=3, pages_failed=1)


# ---------------------------------------------------------------------
# New version while partially ready
# ---------------------------------------------------------------------
def test_a_wrong_upload_can_be_replaced_while_partially_ready(tenant_a, login_as):
    source = make_source(
        tenant_a, status="partially_ready", active_version=1, pages_total=50, pages_ready=5,
        pages_failed=1, chunk_count=30,
    )  # fmt: skip

    response = login_as(tenant_a.owner).post(f"{SOURCES}/{source.id}/new-version", {})

    assert response.status_code == 200, response.content
    body = response.json()
    assert (body["status"], body["version"], body["active_version"]) == ("pending", 2, 1)
    assert counters(source) == (None, None, None, None)


# ---------------------------------------------------------------------
# Priority queue for a tenant's first uploads
# ---------------------------------------------------------------------
def approve_and_get_queue(tenant, login_as, sent_jobs, capture, source):
    with capture(execute=True):
        response = login_as(tenant.owner).post(f"{SOURCES}/{source.id}/approve")
    assert response.status_code == 200, response.content
    ((name, _kwargs, queue),) = sent_jobs
    assert name == INGEST
    return queue


def test_a_tenants_first_upload_goes_to_the_priority_queue(
    tenant_a, tenant_b, login_as, sent_jobs, django_capture_on_commit_callbacks
):
    make_source(tenant_b, status="ready", active_version=1)  # another tenant's: no effect
    make_source(tenant_a, status="failed")  # nothing searchable yet
    source = make_source(tenant_a)

    queue = approve_and_get_queue(
        tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks, source
    )

    assert queue == "ingestion-priority"


@pytest.mark.parametrize("searchable", ["ready", "partially_ready"])
def test_later_uploads_go_to_the_normal_queue(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks, searchable
):
    make_source(tenant_a, status=searchable, active_version=1, pages_total=2, pages_ready=1)
    source = make_source(tenant_a)

    queue = approve_and_get_queue(
        tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks, source
    )

    assert queue == "ingestion"


# ---------------------------------------------------------------------
# The view for chat-service's retrieval (B20)
# ---------------------------------------------------------------------
def active_versions(tenant):
    with tenant_transaction(tenant.tenant.id), connection.cursor() as cursor:
        cursor.execute("SELECT source_id, active_version FROM knowledge_active_versions")
        return {(str(source_id), version) for source_id, version in cursor.fetchall()}


def test_the_view_lists_what_the_chatbot_may_answer_from(tenant_a):
    ready = make_source(tenant_a, status="ready", active_version=1)
    partly = make_source(tenant_a, status="partially_ready", active_version=1)
    # A new version in progress: the chatbot keeps answering from version 1
    renewing = make_source(tenant_a, status="pending", version=2, active_version=1)
    make_source(tenant_a, status="ingesting")  # nothing searchable yet
    make_source(tenant_a, status="deleting", active_version=1)  # being deleted

    assert active_versions(tenant_a) == {
        (str(ready.id), 1),
        (str(partly.id), 1),
        (str(renewing.id), 1),
    }


def test_the_view_only_shows_the_current_tenant(tenant_a, tenant_b):
    mine = make_source(tenant_a, status="ready", active_version=1)
    make_source(tenant_b, status="ready", active_version=3)

    assert active_versions(tenant_a) == {(str(mine.id), 1)}


def test_the_chat_role_may_read_the_view_and_nothing_else(db):
    role = settings.CHAT_DB_USER
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
        if cursor.fetchone() is None:
            pytest.skip(f"role {role} not created here (docker/postgres/init/02-chat-role.sh)")
        cursor.execute(
            "SELECT has_table_privilege(%s, 'knowledge_active_versions', 'SELECT'),"
            "       has_table_privilege(%s, 'knowledge_sources', 'SELECT')",
            [role, role],
        )
        may_read_view, may_read_table = cursor.fetchone()

    assert may_read_view is True
    assert may_read_table is False
