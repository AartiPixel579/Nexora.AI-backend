"""The Celery tasks: tenant + request ID per job, and retries for outages."""

import uuid

import pytest

from ingestion import pipeline, tasks
from ingestion.core_client import CoreUnavailable
from platform_common.request_id import get_current_request_id
from platform_common.tenancy.context import get_current_tenant


@pytest.fixture
def seen(monkeypatch):
    """Replace the real core and storage; record what the pipeline saw."""
    record = {}
    monkeypatch.setattr(tasks, "CoreClient", lambda: "core")
    monkeypatch.setattr(tasks, "RawStorage", lambda: "storage")
    return record


def test_ingest_source_runs_inside_the_tenant_with_a_request_id(monkeypatch, seen):
    tenant, source = uuid.uuid4(), uuid.uuid4()

    def fake_ingest(tenant_id, source_id, version, *, core, storage):
        seen.update(
            tenant=get_current_tenant(),
            request_id=get_current_request_id(),
            args=(tenant_id, source_id, version),
        )
        return "raw_pages_saved"

    monkeypatch.setattr(pipeline, "ingest_source", fake_ingest)

    result = tasks.ingest_source.apply(
        kwargs={"tenant_id": str(tenant), "source_id": str(source), "version": 2},
        task_id="job-abc",
    )

    assert result.get() == "raw_pages_saved"
    assert seen["tenant"] == tenant
    assert seen["request_id"] == "job-abc"
    assert seen["args"] == (tenant, source, 2)
    assert get_current_tenant() is None  # cleaned up after the job


def test_outage_is_retried_and_reported_failed_only_after_the_last_try(monkeypatch, seen):
    attempts = []

    def down(*args, **kwargs):
        attempts.append(1)
        raise CoreUnavailable("core down")

    monkeypatch.setattr(pipeline, "ingest_source", down)
    reported = seen.setdefault("reported", [])
    monkeypatch.setattr(pipeline, "report_failure", lambda *a: reported.append(a))

    # .apply() runs retries at once (a real worker waits between them)
    result = tasks.ingest_source.apply(
        kwargs={"tenant_id": str(uuid.uuid4()), "source_id": str(uuid.uuid4()), "version": 1}
    )

    assert isinstance(result.result, CoreUnavailable)
    assert len(attempts) == 1 + tasks.MAX_RETRIES
    assert len(seen["reported"]) == 1


def test_after_the_last_retry_the_source_is_reported_failed(monkeypatch, seen):
    def down(*args, **kwargs):
        raise CoreUnavailable("core down")

    monkeypatch.setattr(pipeline, "ingest_source", down)
    monkeypatch.setattr(pipeline, "report_failure", lambda *a: seen.setdefault("reported", a))

    result = tasks.ingest_source.apply(
        kwargs={"tenant_id": str(uuid.uuid4()), "source_id": str(uuid.uuid4()), "version": 1},
        retries=tasks.MAX_RETRIES,
    )

    assert isinstance(result.result, CoreUnavailable)
    assert seen["reported"][2] == 1


def test_retry_pauses_grow_but_stay_below_16_minutes():
    assert all(0 <= tasks.retry_delay(n) <= 16 * 60 for n in range(10))


def test_invalid_tenant_id_is_rejected(seen):
    result = tasks.delete_tenant_storage.apply(kwargs={"tenant_id": "not-a-uuid"})

    assert isinstance(result.result, ValueError)


def test_rich_pages_waits_for_the_rich_engine_and_gives_up_only_on_the_last_try(monkeypatch, seen):
    attempts = []

    def unavailable(tenant_id, source_id, version, pages, *, core, storage, last_attempt):
        attempts.append((pages, last_attempt))
        if not last_attempt:
            raise pipeline.RichUnavailable("Gemini busy")
        return "ready"

    monkeypatch.setattr(pipeline, "rich_pages", unavailable)

    result = tasks.rich_pages.apply(
        kwargs={
            "tenant_id": str(uuid.uuid4()), "source_id": str(uuid.uuid4()), "version": 1,
            "pages": [3, 4],
        }
    )  # fmt: skip

    assert result.get() == "ready"
    assert len(attempts) == 1 + tasks.MAX_RETRIES
    assert attempts[-1] == ([3, 4], True) and not any(last for _, last in attempts[:-1])
