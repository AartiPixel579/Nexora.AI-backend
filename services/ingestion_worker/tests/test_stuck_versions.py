"""The check for versions stuck in the fast-first flow (B15 part 3; decision 0015)."""

import uuid

import pytest
from django.core.management import call_command
from django.db import connection

from ingestion import pipeline
from ingestion.chunk_store import ChunkStore
from platform_common.tenancy.db import tenant_transaction
from tests.test_pipeline import pdf_source, reads, rich, run

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def drop_chunks(tenant_id):
    yield
    ChunkStore().drop_tenant(tenant_id)


def age(tenant_id, minutes):
    """Pretend nothing happened to the tenant's pages and sources for `minutes`."""
    with tenant_transaction(tenant_id), connection.cursor() as cursor:
        for table in ("source_pages", "source_state"):
            cursor.execute(
                f"UPDATE {table} SET updated_at = now() - make_interval(mins => %s)", [minutes]
            )


@pytest.fixture
def waiting(in_tenant, fake_core, storage, settings, tmp_path):
    """A PDF whose text page is searchable and whose scan waits for the rich pass."""
    from tests.documents import digital_page, scanned_page

    settings.EXTRACTION_STRATEGY = "hybrid"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, digital_page, scanned_page))
    assert run(in_tenant, fake_core, storage, source) == "partially_ready"
    return source


def test_open_pages_count_as_stuck_only_after_a_quiet_time(in_tenant, waiting):
    store = ChunkStore()
    assert in_tenant in store.tenants_with_chunks()
    assert store.stuck_versions(in_tenant, quiet_minutes=120) == []

    age(in_tenant, 180)

    assert store.stuck_versions(in_tenant, quiet_minutes=120) == [(uuid.UUID(waiting["id"]), 1)]


def test_a_stuck_version_gets_its_batches_and_counters_again(in_tenant, fake_core, waiting):
    sent = []
    before = len(fake_core.status_updates)

    result = pipeline.check_version(
        in_tenant, uuid.UUID(waiting["id"]), 1, core=fake_core.client(),
        send_batch=lambda tenant, source, version, pages: sent.append((version, list(pages))),
    )  # fmt: skip

    assert result == "partially_ready"
    assert sent == [(1, [2])]
    assert fake_core.status_updates[before]["status"] == "partially_ready"


def test_ready_is_sent_again_when_core_missed_it(in_tenant, fake_core, storage, waiting):
    rich(in_tenant, fake_core, storage, waiting, [2], reads({2: "Scan text from Gemini"}))
    source_id = uuid.UUID(waiting["id"])
    check = {"core": fake_core.client(), "send_batch": lambda *a: None}

    assert pipeline.check_version(in_tenant, source_id, 1, **check) == "ok"  # core has ready

    waiting["status"] = "partially_ready"  # core was down when "ready" was sent
    assert pipeline.check_version(in_tenant, source_id, 1, **check) == "ready"
    assert fake_core.status_updates[-1]["status"] == "ready"


def test_finished_versions_are_checked_for_two_days_only(in_tenant, fake_core, storage, waiting):
    rich(in_tenant, fake_core, storage, waiting, [2], reads({2: "Scan text from Gemini"}))
    store = ChunkStore()

    age(in_tenant, 180)
    assert len(store.stuck_versions(in_tenant, quiet_minutes=120)) == 1
    age(in_tenant, 3 * 24 * 60)
    assert store.stuck_versions(in_tenant, quiet_minutes=120) == []


def test_deleted_and_outdated_sources_are_left_alone(in_tenant, fake_core, waiting):
    source_id = uuid.UUID(waiting["id"])
    check = {"core": fake_core.client(), "send_batch": lambda *a: pytest.fail("no batches")}

    waiting["status"] = "deleting"
    assert pipeline.check_version(in_tenant, source_id, 1, **check) == "outdated"
    waiting["status"], waiting["version"] = "partially_ready", 2
    assert pipeline.check_version(in_tenant, source_id, 1, **check) == "outdated"

    ChunkStore().mark_deleted(in_tenant, source_id)
    age(in_tenant, 180)
    assert ChunkStore().stuck_versions(in_tenant, quiet_minutes=120) == []


def test_a_scan_only_pdf_can_be_found_before_it_has_chunks(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import scanned_page

    settings.EXTRACTION_STRATEGY = "hybrid"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, scanned_page))
    assert run(in_tenant, fake_core, storage, source) == "ingesting"

    age(in_tenant, 180)

    assert in_tenant in ChunkStore().tenants_with_chunks()
    assert ChunkStore().stuck_versions(in_tenant, quiet_minutes=120) == [
        (uuid.UUID(source["id"]), 1)
    ]


def test_the_command(in_tenant, fake_core, waiting, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(
        "ingestion.management.commands.resend_stuck_versions.CoreClient", fake_core.client
    )
    monkeypatch.setattr(pipeline, "send_rich_batch", lambda *args: sent.append(args[3]))
    age(in_tenant, 180)

    call_command("resend_stuck_versions", "--dry-run")
    assert sent == [] and "(dry run)" in capsys.readouterr().out

    call_command("resend_stuck_versions", "--minutes", "120")
    out = capsys.readouterr().out
    assert sent == [[2]]
    assert f"source {waiting['id']} v1: partially_ready" in out
