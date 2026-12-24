"""The ingestion steps from docs/contracts/celery-tasks.md, with a fake core and a fake
embedding service (no Gemini, no key), on the real Postgres and file storage."""

import hashlib
import math
import uuid
from datetime import UTC, datetime

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from django.db import connection, transaction

from ingestion import pipeline
from ingestion.chunk_store import ChunkStore
from ingestion.core_client import CoreUnavailable
from ingestion.embedding.gemini_embedder import DOCUMENT, EmbeddingError
from ingestion.indexing import Indexer
from ingestion.pages import CrawlError
from ingestion.storage import version_prefix
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_source
from tests.test_storage import keys
from tests.test_storage import page as raw_page

pytestmark = pytest.mark.django_db(transaction=True)

ARTICLE = (
    "Refunds are paid within fourteen days after we receive the returned item. "
    "You can change your delivery address until the order has been packed. "
)


def html(title="Help", words=ARTICLE * 4):
    return (
        f"<html><head><title>{title}</title></head><body><nav>Home Shop Careers</nav>"
        f"<main><h1>{title}</h1><p>{words}</p></main><footer>Privacy</footer></body></html>"
    ).encode()


def page(url="https://example.com/help", body=None, content_type="text/html"):
    return raw_page(url, body=html() if body is None else body, content_type=content_type)


class FakeEmbedder:
    """768 numbers per text, from a hash (no network); records what it was asked."""

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def embed(self, texts, task_type):
        self.calls.append((list(texts), task_type))
        if self.fail:
            raise EmbeddingError("The embedding service is not available.")
        vectors = []
        for text in texts:
            seed = hashlib.sha256(text.encode()).digest()
            vector = [seed[i % 32] - 127.5 + i % 7 for i in range(768)]
            length = math.sqrt(sum(v * v for v in vector))
            vectors.append([v / length for v in vector])
        return vectors


def fetch_ok(url, crawl):
    return [page(url)]


def run(
    tenant_id, fake_core, storage, source, version=None, fetch=fetch_ok, embedder=None,
    batches=None, **options,
):  # fmt: skip
    return pipeline.ingest_source(
        tenant_id,
        uuid.UUID(source["id"]),
        version or source["version"],
        core=fake_core.client(),
        storage=storage,
        fetch=fetch,
        indexer=Indexer(embedder=embedder or FakeEmbedder()),
        send_batch=lambda tenant, source_id, v, pages: (
            batches if batches is not None else []
        ).append((v, list(pages))),
        **options,
    )


def stored(tenant_id, source_id=None):
    """(version, page_number, url, text) of the tenant's chunks (as the tenant, RLS)."""
    with tenant_transaction(tenant_id), connection.cursor() as cursor:
        cursor.execute(
            "SELECT version, page_number, url, text, embedding_model FROM chunks"
            + (" WHERE source_id = %s" if source_id else "")
            + " ORDER BY version, page_number NULLS FIRST, chunk_index",
            [str(source_id)] if source_id else [],
        )
        return cursor.fetchall()


@pytest.fixture(autouse=True)
def drop_chunks(tenant_id):
    yield
    ChunkStore().drop_tenant(tenant_id)


def test_url_source_is_crawled_and_saved(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4(), version=2))
    seen = {}

    def fetch(url, crawl):
        seen.update(url=url, crawl=crawl)
        return [page(url)]

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "ready"

    assert seen == {"url": source["url"], "crawl": {"max_pages": 200, "max_depth": 10}}
    chunks = stored(in_tenant)
    assert fake_core.status_updates == [
        {"version": 2, "status": "ingesting"},
        {
            "version": 2, "status": "ready", "chunk_count": len(chunks),
            "pages_total": 1, "pages_ready": 1, "pages_failed": 0,
        },
    ]  # fmt: skip
    manifest = storage.read_manifest(in_tenant, uuid.UUID(source["id"]), 2)
    assert manifest["page_count"] == 1
    assert source["status"] == "ready"
    version, page_number, url, text, model = chunks[0]
    assert (version, page_number, url, model) == (2, 1, source["url"], "gemini-embedding-001@768")
    assert text.startswith("# Help") and "Careers" not in text  # clean text (0019)


def test_running_the_same_job_twice_is_safe(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    run(in_tenant, fake_core, storage, source)
    first = stored(in_tenant)
    assert run(in_tenant, fake_core, storage, source) == "ready"

    assert len(keys(storage, version_prefix(in_tenant, uuid.UUID(source["id"]), 1))) == 2
    assert stored(in_tenant) == first


def test_source_gone(in_tenant, fake_core, storage):
    source = make_source(uuid.uuid4())  # never added to core

    assert run(in_tenant, fake_core, storage, source) == "source_gone"


@pytest.mark.parametrize(
    "changes", [{"version": 3}, {"status": "deleting"}], ids=["newer version", "deleting"]
)
def test_outdated_jobs_stop_without_crawling(in_tenant, fake_core, storage, changes):
    source = fake_core.add(make_source(uuid.uuid4(), **changes))

    def fetch(url, crawl):
        raise AssertionError("must not crawl")

    assert run(in_tenant, fake_core, storage, source, version=1, fetch=fetch) == "outdated"
    assert fake_core.status_updates == []


def learned(question, answer, **changes):
    fields = {"content": {"question": question, "answer": answer}, **changes}
    return make_source(
        uuid.uuid4(), type="learned_answer", name="Learned answer", url=None, crawl=None,
        **fields,
    )  # fmt: skip


def test_a_learned_answer_becomes_searchable(in_tenant, fake_core, storage):
    """Decision 0013: core approves a candidate -> learned_answer source -> the normal job."""
    source = fake_core.add(
        learned(
            "Can I change my delivery address after ordering?",
            "Yes, until the parcel ships. Call us on <PHONE_NUMBER_1> with your order number.",
        )
    )
    embedder = FakeEmbedder()

    assert run(in_tenant, fake_core, storage, source, embedder=embedder) == "ready"

    assert fake_core.status_updates == [
        {"version": 1, "status": "ingesting"},
        {"version": 1, "status": "ready", "chunk_count": 1},  # no pages (celery-tasks.md)
    ]
    ((version, page, url, text, model),) = stored(in_tenant, source["id"])
    assert (version, page, url, model) == (1, None, None, "gemini-embedding-001@768")
    assert text == (
        "**Question:** Can I change my delivery address after ordering?\n\n"
        "**Answer:** Yes, until the parcel ships. Call us on <PHONE_NUMBER_1> with your "
        "order number."  # placeholders from core's privacy layers stay as they are
    )
    # The question is in front of what is embedded, so a visitor's question matches it
    ((texts, _),) = embedder.calls
    assert texts[0].startswith("Can I change my delivery address after ordering?")


def test_a_long_learned_answer_keeps_its_question_on_every_chunk(in_tenant, fake_core, storage):
    steps = "\n\n".join(
        f"Step {n}: " + "open the settings page and check it. " * 20 for n in range(8)
    )
    source = fake_core.add(learned("How do I reset the router?", steps))
    embedder = FakeEmbedder()

    assert run(in_tenant, fake_core, storage, source, embedder=embedder) == "ready"

    ((texts, _),) = embedder.calls
    assert len(texts) > 1
    assert all(text.startswith("How do I reset the router?") for text in texts)


def test_a_learned_answer_without_an_answer_fails(in_tenant, fake_core, storage):
    for content in ({"question": "Opening hours?", "answer": "   "}, None):
        source = fake_core.add(learned("", "", content=content))

        assert run(in_tenant, fake_core, storage, source) == "failed"
        assert fake_core.status_updates[-1] == {
            "version": 1, "status": "failed", "status_detail": pipeline.NO_TEXT_FAILURE,
        }  # fmt: skip


def test_a_learned_answer_is_deleted_like_any_source(in_tenant, fake_core, storage):
    source = fake_core.add(learned("Opening hours?", "Monday to Friday, 9 to 5."))
    run(in_tenant, fake_core, storage, source)
    source["status"] = "deleting"

    result = pipeline.delete_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    assert result == "deleted" and stored(in_tenant, source["id"]) == []


def test_unknown_source_types_are_left_alone(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4(), type="something_new"))

    assert run(in_tenant, fake_core, storage, source) == "not_supported"
    assert fake_core.status_updates == []


def test_crawl_error_is_reported_as_failed(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        raise CrawlError("The website could not be reached.")

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "failed"
    assert fake_core.status_updates[-1] == {
        "version": 1,
        "status": "failed",
        "status_detail": "The website could not be reached.",
    }


def test_time_limit_is_reported_as_failed(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        raise SoftTimeLimitExceeded()

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "failed"
    assert fake_core.status_updates[-1]["status_detail"] == pipeline.TIMEOUT_FAILURE


def test_unexpected_error_is_failed_without_internal_details(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        raise KeyError("internal detail")

    with pytest.raises(KeyError):
        run(in_tenant, fake_core, storage, source, fetch=fetch)
    assert fake_core.status_updates[-1]["status_detail"] == pipeline.GENERIC_FAILURE


def test_outage_is_left_to_the_retry(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        raise CoreUnavailable("core down")

    with pytest.raises(CoreUnavailable):
        run(in_tenant, fake_core, storage, source, fetch=fetch)
    assert fake_core.status_updates == [{"version": 1, "status": "ingesting"}]


def test_report_failure_never_raises(in_tenant, fake_core):
    fake_core.fail_with = 503

    pipeline.report_failure(fake_core.client(), uuid.uuid4(), 1)


def put_original(storage, tenant_id, source_id) -> str:
    key = f"tenants/{tenant_id}/sources/{source_id}/originals/v1/guide.pdf"
    storage.client.put_object(Bucket=storage.bucket, Key=key, Body=b"%PDF-1.4 kept")
    return key


def test_delete_source_removes_chunks_and_made_files_keeps_the_original(
    in_tenant, fake_core, storage
):
    source = fake_core.add(make_source(uuid.uuid4()))
    other = fake_core.add(make_source(uuid.uuid4()))
    run(in_tenant, fake_core, storage, source)
    run(in_tenant, fake_core, storage, other)
    original = put_original(storage, in_tenant, source["id"])
    source["status"] = "deleting"

    result = pipeline.delete_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    assert result == "deleted"
    # decision 0034: only the original stays, so the source can be restored
    assert keys(storage, f"tenants/{in_tenant}/sources/{source['id']}/") == [original]
    assert source["status"] == "deleted"
    assert stored(in_tenant, source["id"]) == []
    assert stored(in_tenant, other["id"])  # the other source keeps its chunks


def deleted_source(fake_core, removed_after: str) -> dict:
    return fake_core.add(
        make_source(uuid.uuid4(), status="deleted", version=2, removed_after=removed_after)
    )


def test_purge_removes_every_file_then_the_row(in_tenant, fake_core, storage):
    source = deleted_source(fake_core, "2026-01-01T00:00:00+00:00")
    put_original(storage, in_tenant, source["id"])

    result = pipeline.purge_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    assert result == "removed"
    assert keys(storage, f"tenants/{in_tenant}/sources/{source['id']}/") == []
    assert fake_core.sources == {}


@pytest.mark.parametrize("status", ["approved", "ready", "deleting"])
def test_purge_never_touches_a_source_that_is_not_deleted(in_tenant, fake_core, storage, status):
    source = fake_core.add(make_source(uuid.uuid4(), status=status))  # e.g. restored meanwhile
    original = put_original(storage, in_tenant, source["id"])

    result = pipeline.purge_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    assert result == "not_due"
    assert keys(storage, f"tenants/{in_tenant}/sources/{source['id']}/") == [original]
    assert source["id"] in fake_core.sources


def test_purge_trusts_core_and_stops_when_core_refuses(in_tenant, fake_core, storage):
    """No clock comparison in the worker: core's 409 on purged is the final word."""
    source = deleted_source(fake_core, "2999-01-01T00:00:00+00:00")

    result = pipeline.purge_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    assert result == "core_refused"
    assert source["id"] in fake_core.sources


def test_purge_of_a_source_already_gone_is_done(in_tenant, fake_core, storage):
    assert (
        pipeline.purge_source(in_tenant, uuid.uuid4(), core=fake_core.client(), storage=storage)
        == "gone"
    )


def test_after_a_delete_only_a_restore_approved_later_is_read(in_tenant, fake_core, storage):
    # The worker keeps core's deleted_at with the mark (decision 0034): a job queued before
    # the delete stays refused, a restore approved after it is read again
    source = fake_core.add(make_source(uuid.uuid4(), approved_at="2026-12-24T09:00:00Z"))
    run(in_tenant, fake_core, storage, source)
    source.update(status="deleting", deleted_at="2026-12-24T10:00:00Z")
    pipeline.delete_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    late = fake_core.add(
        make_source(uuid.UUID(source["id"]), version=1, approved_at="2026-12-24T09:00:00Z")
    )
    assert run(in_tenant, fake_core, storage, late) == "outdated"
    restored = fake_core.add(
        make_source(uuid.UUID(source["id"]), version=2, approved_at="2026-12-24T11:00:00Z")
    )
    assert run(in_tenant, fake_core, storage, restored) == "ready"
    assert {row[0] for row in stored(in_tenant, source["id"])} == {2}


def test_delete_source_twice_is_safe(in_tenant, fake_core, storage):
    source_id = uuid.uuid4()  # already gone in core and in storage

    assert (
        pipeline.delete_source(in_tenant, source_id, core=fake_core.client(), storage=storage)
        == "deleted"
    )


def test_delete_source_when_core_refuses(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4(), status="ready"))

    result = pipeline.delete_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    assert result == "core_refused"


def test_delete_tenant_storage(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))
    run(in_tenant, fake_core, storage, source)

    assert pipeline.delete_tenant_storage(in_tenant, storage=storage) == "deleted"
    assert keys(storage, f"tenants/{in_tenant}/") == []
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s)", [f"chunks_{in_tenant.hex}"])
        assert cursor.fetchone()[0] is None  # the partition is gone
    assert pipeline.delete_tenant_storage(in_tenant, storage=storage) == "deleted"  # again


def test_whole_flow_with_the_real_crawler(in_tenant, fake_core, storage, settings):
    from ingestion.crawl import crawl_site
    from tests.test_site import LocalSite
    from tests.test_site import page as html_page

    settings.CRAWL_REQUEST_DELAY_SECONDS = 0
    settings.CRAWL_JS_ENABLED = False
    text = ARTICLE * 4  # enough words to be kept as clean text (0019)
    pages = {
        "/": (200, "text/html", html_page("Home", ["/a"], text=text)),
        "/a": (200, "text/html", html_page("A", text=text)),
    }
    with LocalSite(pages) as site:
        source = fake_core.add(make_source(uuid.uuid4(), url=site.url("/")))

        def fetch(url, crawl):
            return crawl_site(url, crawl, test_hosts=[site.host])

        assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "ready"

    manifest = storage.read_manifest(in_tenant, uuid.UUID(source["id"]), 1)
    assert manifest["page_count"] == 2
    assert {p["rendered"] for p in manifest["pages"]} == {False}
    assert [row[1] for row in stored(in_tenant)] == [1, 2]  # both pages searchable


def file_source(tenant_id, storage, data: bytes, content_type: str) -> dict:
    source_id = uuid.uuid4()
    key = f"tenants/{tenant_id}/sources/{source_id}/originals/v1/document"
    storage.client.put_object(Bucket=storage.bucket, Key=key, Body=data)
    return make_source(
        source_id, type="file", url=None, crawl=None, object_key=key, content_type=content_type
    )


def test_file_source_text_is_extracted_and_saved(in_tenant, fake_core, storage, settings, tmp_path):
    from tests.documents import digital_page, make_pdf

    settings.EXTRACTION_STRATEGY = "fast"
    data = make_pdf(tmp_path / "a.pdf", digital_page).read_bytes()
    source = fake_core.add(file_source(in_tenant, storage, data, "application/pdf"))

    assert run(in_tenant, fake_core, storage, source) == "ready"

    prefix = version_prefix(in_tenant, uuid.UUID(source["id"]), 1)
    assert keys(storage, prefix) == [
        f"{prefix}extracted/document.md",
        f"{prefix}extracted/extraction.json",
    ]
    body = storage.client.get_object(Bucket=storage.bucket, Key=f"{prefix}extracted/document.md")
    assert body["Body"].read().decode().startswith("<!-- page 1 -->")
    assert source["status"] == "ready"
    ready = fake_core.status_updates[-1]
    assert (ready["pages_total"], ready["pages_ready"], ready["pages_failed"]) == (1, 1, 0)
    assert {row[1] for row in stored(in_tenant)} == {1}  # page numbers kept


def test_unreadable_file_is_reported_as_failed(in_tenant, fake_core, storage):
    source = fake_core.add(file_source(in_tenant, storage, b"not a pdf", "application/pdf"))

    assert run(in_tenant, fake_core, storage, source) == "failed"
    assert fake_core.status_updates[-1]["status_detail"] == "The file is not a valid PDF file."


# ----------------------------------------------------------------- B16: pages, versions
def test_pages_without_text_count_as_failed(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        return [
            page(url),
            page(url + "/empty", body=b"<html><body><main><p>Loading</p></main></body></html>"),
            page(url + "/file.pdf", body=b"%PDF-", content_type="application/pdf"),  # not a page
        ]

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "ready"
    ready = fake_core.status_updates[-1]
    assert (ready["pages_total"], ready["pages_ready"], ready["pages_failed"]) == (2, 1, 1)


def test_a_source_without_any_text_fails(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        return [page(url, body=b"<html><body><main>Hi</main></body></html>")]

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "failed"
    assert fake_core.status_updates[-1] == {
        "version": 1, "status": "failed", "status_detail": pipeline.NO_TEXT_FAILURE,
    }  # fmt: skip
    assert stored(in_tenant) == []


def test_a_new_version_replaces_the_old_chunks_after_ready(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))
    run(in_tenant, fake_core, storage, source)
    assert {row[0] for row in stored(in_tenant)} == {1}

    source["version"] = 2  # the client uploaded a new version
    source["status"] = "approved"

    def fetch(url, crawl):
        return [page(url, body=html("Help v2"))]

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "ready"
    rows = stored(in_tenant)
    assert {row[0] for row in rows} == {2}
    assert rows[0][3].startswith("# Help v2")


def test_a_late_job_of_an_older_version_stops_without_writing(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))
    ChunkStore().start_version(in_tenant, uuid.UUID(source["id"]), 2)  # v2 already started

    assert run(in_tenant, fake_core, storage, source) == "outdated"
    assert stored(in_tenant) == []
    assert fake_core.status_updates == []  # never "ingesting": nothing is left stuck


def test_making_an_older_version_live_is_read_again(in_tenant, fake_core, storage):
    # Decision 0027: v3 was read; "make v2 live" sets the source back to v2 (approved later).
    # Before: start_version(2) refused it as outdated and the source stayed "ingesting".
    source = fake_core.add(make_source(uuid.uuid4(), version=2, approved_at="2026-12-24T11:00:00Z"))
    ChunkStore().start_version(
        in_tenant, uuid.UUID(source["id"]), 3, datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    )

    assert run(in_tenant, fake_core, storage, source) == "ready"
    assert {row[0] for row in stored(in_tenant)} == {2}
    assert fake_core.status_updates[0] == {"version": 2, "status": "ingesting"}


def test_a_delete_during_ingestion_stops_the_writes(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        # The client deletes the source while the worker is still crawling
        ChunkStore().mark_deleted(in_tenant, uuid.UUID(source["id"]))
        return [page(url)]

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "outdated"
    assert stored(in_tenant) == []
    assert fake_core.status_updates[-1]["status"] == "ingesting"  # never "ready"


def test_an_embedding_outage_is_left_to_the_retry(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    with pytest.raises(EmbeddingError):
        run(in_tenant, fake_core, storage, source, embedder=FakeEmbedder(fail=True))
    assert fake_core.status_updates == [{"version": 1, "status": "ingesting"}]
    assert stored(in_tenant) == []


def test_chunks_are_embedded_as_documents_with_their_section_path(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4(), name="Help centre"))
    embedder = FakeEmbedder()

    run(in_tenant, fake_core, storage, source, embedder=embedder)

    texts, task_type = embedder.calls[0]
    assert task_type == DOCUMENT
    assert texts[0].startswith("Help › Help\n\n# Help")  # page title › section, then the text


# ------------------------------------------- B15 part 3: fast first, rich pass (0015)
from ingestion.extract import RichPage  # noqa: E402


def reads(texts=None, fail=()):
    """A fake rich engine: {page: text}; pages in `fail` come back as a service failure."""
    asked = []

    def read(tenant_id, source_id, object_key, content_type, pages, *, storage):
        asked.append(list(pages))
        found = []
        for number in pages:
            if number in fail:
                found.append(RichPage(number, "", ["failed", "rich_failed"]))
            elif texts and number in texts:
                found.append(RichPage(number, texts[number], []))
            else:
                found.append(RichPage(number, "", ["empty", "rich_failed"]))
        return found

    read.asked = asked
    return read


def rich(tenant_id, fake_core, storage, source, pages, read, last_attempt=False, version=1):
    return pipeline.rich_pages(
        tenant_id, uuid.UUID(source["id"]), version, pages, core=fake_core.client(),
        storage=storage, read=read, indexer=Indexer(embedder=FakeEmbedder()),
        last_attempt=last_attempt,
    )  # fmt: skip


def pdf_source(tenant_id, storage, tmp_path, *builders):
    from tests.documents import make_pdf

    data = make_pdf(tmp_path / "a.pdf", *builders).read_bytes()
    return file_source(tenant_id, storage, data, "application/pdf")


def revisions(tenant_id):
    with tenant_transaction(tenant_id), connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT page_number, revision FROM chunks ORDER BY page_number, revision"
        )
        return cursor.fetchall()


def without(update, *names):
    return {k: v for k, v in update.items() if k not in names}


def test_text_pages_are_searchable_at_once_and_scans_follow(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import digital_page, scanned_page

    settings.EXTRACTION_STRATEGY = "hybrid"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, digital_page, scanned_page))
    batches = []

    assert run(in_tenant, fake_core, storage, source, batches=batches) == "partially_ready"
    partly = fake_core.status_updates[-1]
    assert without(partly, "chunk_count") == {
        "version": 1, "status": "partially_ready",
        "pages_total": 2, "pages_ready": 1, "pages_failed": 0,
    }  # fmt: skip
    assert batches == [(1, [2])]
    assert revisions(in_tenant) == [(1, 1)]

    read = reads({2: "Refund within 14 days, as the scanned page says."})
    assert rich(in_tenant, fake_core, storage, source, [2], read) == "ready"
    ready = fake_core.status_updates[-1]
    assert without(ready, "chunk_count") == {
        "version": 1, "status": "ready", "pages_total": 2, "pages_ready": 2, "pages_failed": 0,
    }  # fmt: skip
    assert ready["chunk_count"] == len(stored(in_tenant)) > partly["chunk_count"]
    assert revisions(in_tenant) == [(1, 1), (2, 2)]
    assert source["status"] == "ready"


def test_the_rich_pass_replaces_a_pages_fast_text(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import digital_page

    settings.EXTRACTION_STRATEGY = "rich_first"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, digital_page))
    batches = []
    run(in_tenant, fake_core, storage, source, batches=batches)
    assert batches == [(1, [1])]

    rich(in_tenant, fake_core, storage, source, [1], reads({1: "# Refunds\n\nGemini text."}))

    assert revisions(in_tenant) == [(1, 2)]  # one revision per page (0004, point 12)
    assert [row[3] for row in stored(in_tenant)] == ["# Refunds\n\nGemini text."]


def test_rich_pages_go_out_in_batches_of_five(in_tenant, fake_core, storage, settings, tmp_path):
    from tests.documents import digital_page

    settings.EXTRACTION_STRATEGY = "rich_first"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, *[digital_page] * 12))
    batches = []

    run(in_tenant, fake_core, storage, source, batches=batches)

    assert batches == [(1, [1, 2, 3, 4, 5]), (1, [6, 7, 8, 9, 10]), (1, [11, 12])]
    texts = {n: f"Page {n} as Gemini read it." for n in range(1, 13)}
    results = [
        rich(in_tenant, fake_core, storage, source, pages, reads(texts))
        for pages in ([11, 12], [1, 2, 3, 4, 5], [6, 7, 8, 9, 10])  # any order
    ]
    assert results == ["partially_ready", "partially_ready", "ready"]
    assert [u["status"] for u in fake_core.status_updates].count("ready") == 1


def test_a_scan_only_pdf_stays_ingesting_until_a_page_is_read(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import scanned_page

    settings.EXTRACTION_STRATEGY = "hybrid"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, scanned_page, scanned_page))
    batches = []

    assert run(in_tenant, fake_core, storage, source, batches=batches) == "ingesting"
    assert [u["status"] for u in fake_core.status_updates] == ["ingesting"]
    assert batches == [(1, [1, 2])]

    read = reads({1: "Refund within 14 days, read from the scan."})
    assert rich(in_tenant, fake_core, storage, source, [1, 2], read, last_attempt=True) == "ready"
    assert fake_core.status_updates[-1]["status_detail"] == "Page 2 could not be read."
    assert (fake_core.status_updates[-1]["pages_ready"], source["status"]) == (1, "ready")


def test_a_scan_nobody_can_read_fails(in_tenant, fake_core, storage, settings, tmp_path):
    from tests.documents import scanned_page

    settings.EXTRACTION_STRATEGY = "hybrid"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, scanned_page))
    run(in_tenant, fake_core, storage, source)

    assert rich(in_tenant, fake_core, storage, source, [1], reads(), last_attempt=True) == "failed"
    assert fake_core.status_updates[-1] == {
        "version": 1, "status": "failed", "status_detail": pipeline.NO_TEXT_FAILURE,
    }  # fmt: skip


def test_while_the_rich_engine_is_down_the_batch_waits(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import digital_page

    settings.EXTRACTION_STRATEGY = "rich_first"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, digital_page, digital_page))
    run(in_tenant, fake_core, storage, source)
    before = list(fake_core.status_updates)

    with pytest.raises(pipeline.RichUnavailable):
        rich(in_tenant, fake_core, storage, source, [1, 2], reads({1: "Gemini 1"}, fail={2}))
    assert fake_core.status_updates == before and revisions(in_tenant) == [(1, 1), (2, 1)]

    # The last try: page 2 keeps its fast text, so the source is ready with both pages
    last = rich(
        in_tenant, fake_core, storage, source, [1, 2], reads({1: "Gemini 1"}, fail={2}),
        last_attempt=True,
    )  # fmt: skip
    assert last == "ready"
    assert revisions(in_tenant) == [(1, 2), (2, 1)]
    assert without(fake_core.status_updates[-1], "chunk_count", "version", "status") == {
        "pages_total": 2, "pages_ready": 2, "pages_failed": 0,
    }  # fmt: skip


def test_a_crashed_rich_batch_is_tried_again(in_tenant, fake_core, storage, settings, tmp_path):
    from ingestion.extraction.base import ExtractionError
    from tests.documents import digital_page

    settings.EXTRACTION_STRATEGY = "rich_first"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, digital_page))
    run(in_tenant, fake_core, storage, source)

    def crash(*args, **kwargs):
        raise ExtractionError("Something went wrong while reading the document.")

    with pytest.raises(pipeline.RichUnavailable):
        rich(in_tenant, fake_core, storage, source, [1], crash)
    assert rich(in_tenant, fake_core, storage, source, [1], crash, last_attempt=True) == "ready"


def test_a_batch_of_an_old_or_deleted_version_writes_nothing(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import scanned_page

    settings.EXTRACTION_STRATEGY = "hybrid"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, scanned_page))
    run(in_tenant, fake_core, storage, source)
    read = reads({1: "Late text"})

    source["version"] = 2  # a new upload while v1's rich pass was waiting
    assert rich(in_tenant, fake_core, storage, source, [1], read) == "outdated"
    source["version"], source["status"] = 1, "deleting"
    assert rich(in_tenant, fake_core, storage, source, [1], read) == "outdated"
    source["status"] = "ingesting"
    ChunkStore().start_version(in_tenant, uuid.UUID(source["id"]), 2)  # v2's job started
    assert rich(in_tenant, fake_core, storage, source, [1], read) == "outdated"
    assert read.asked == [[1]] and stored(in_tenant) == []


def test_a_job_delivered_again_does_not_read_again(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import digital_page, scanned_page

    settings.EXTRACTION_STRATEGY = "hybrid"
    source = fake_core.add(pdf_source(in_tenant, storage, tmp_path, digital_page, scanned_page))
    run(in_tenant, fake_core, storage, source)

    def never(*args, **kwargs):
        raise AssertionError("pass 1 must not run again")

    batches = []
    again = run(in_tenant, fake_core, storage, source, batches=batches, extract=never)
    assert (again, batches) == ("partially_ready", [(1, [2])])  # open pages sent again

    rich(in_tenant, fake_core, storage, source, [2], reads({2: "Scan text from Gemini"}))
    batches.clear()
    assert run(in_tenant, fake_core, storage, source, batches=batches, extract=never) == "ready"
    assert batches == []
    # A batch delivered again after "ready": same result, nothing breaks
    assert rich(in_tenant, fake_core, storage, source, [2], reads({2: "Scan text"})) == "ready"


def test_website_pages_that_had_no_text_are_counted_not_numbered(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    def fetch(url, crawl):
        return [page(url), page(url + "/empty", body=b"<html><body><main>Hi</main></body></html>")]

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "ready"
    assert fake_core.status_updates[-1]["status_detail"] == (
        "1 page of the website had no readable text."
    )


# ---------------------------------------------------------------------
# PDF and DOCX files found on a website (decision 0025)
# ---------------------------------------------------------------------
PDF_TYPE = "application/pdf"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def website_with_files(tmp_path, *pdf_builders, docx=True, broken=False):
    """A crawl result: one web page, a PDF, optionally a DOCX and a broken 'PDF'."""
    from tests.documents import make_docx, make_pdf

    def fetch(url, crawl):
        found = [page(url)]
        pdf = make_pdf(tmp_path / "brochure.pdf", *pdf_builders).read_bytes()
        found.append(page("https://example.com/files/Price%20List.pdf", pdf, PDF_TYPE))
        if docx:
            data = make_docx(tmp_path / "terms.docx").read_bytes()
            found.append(page("https://example.com/terms.docx", data, DOCX_TYPE))
        if broken:
            found.append(page("https://example.com/broken.pdf", b"%PDF-1.7 broken", PDF_TYPE))
        return found

    return fetch


def test_website_files_are_read_after_the_web_pages(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import digital_page

    settings.EXTRACTION_STRATEGY = "fast"
    source = fake_core.add(make_source(uuid.uuid4()))
    fetch = website_with_files(tmp_path, digital_page, digital_page, broken=True)

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "ready"

    pages = {}
    for _version, number, url, text, _model in stored(in_tenant):
        pages.setdefault(number, (url, text))
    # 1 = the web page; 2-3 = the PDF's pages; 4 = the DOCX; the broken file is skipped
    assert sorted(pages) == [1, 2, 3, 4]
    assert pages[1][0] == source["url"]
    assert pages[2][0] == "https://example.com/files/Price%20List.pdf#page=1"
    assert pages[3][0] == "https://example.com/files/Price%20List.pdf#page=2"
    assert pages[4][0] == "https://example.com/terms.docx"
    assert "Refund policy" in pages[2][1] and "10 EUR" in pages[4][1]
    assert fake_core.status_updates[-1]["pages_total"] == 4
    files = storage.read_file_map(in_tenant, uuid.UUID(source["id"]), 1)
    assert [(f["title"], f["first_page"], f["page_count"]) for f in files] == [
        ("Price List.pdf", 2, 2),
        ("terms.docx", 4, 1),
    ]


def test_only_the_plans_pages_of_a_website_file_are_read(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import digital_page

    settings.EXTRACTION_STRATEGY = "fast"
    crawl = {"max_pages": 200, "max_depth": 10, "website_file_pages": 2}
    source = fake_core.add(make_source(uuid.uuid4(), crawl=crawl))
    fetch = website_with_files(tmp_path, *[digital_page] * 5, docx=False)

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "ready"

    numbers = sorted({row[1] for row in stored(in_tenant)})
    assert numbers == [1, 2, 3]  # the web page + the first 2 of 5 PDF pages


@pytest.mark.parametrize(
    ("crawl", "expected"),
    [
        ({"website_file_pages": 300}, 300),
        ({"website_file_pages": 9999}, 500),  # never above the document limit
        ({"website_file_pages": 0}, 1),
        ({}, 20),  # core did not send it: the free plan's value
        (None, 20),
    ],
)
def test_pages_per_website_file_come_from_the_plan(crawl, expected):
    assert pipeline.website_file_pages({"crawl": crawl}) == expected


def test_hard_pdf_pages_of_a_website_go_to_the_rich_engine(
    in_tenant, fake_core, storage, settings, tmp_path
):
    from tests.documents import digital_page

    settings.EXTRACTION_STRATEGY = "rich_first"
    source = fake_core.add(make_source(uuid.uuid4()))
    fetch = website_with_files(tmp_path, digital_page, digital_page, docx=False)
    batches = []

    assert run(in_tenant, fake_core, storage, source, fetch=fetch, batches=batches) == (
        "partially_ready"
    )
    assert batches == [(1, [2, 3])]  # the PDF's pages, numbered after the web page

    asked = []

    def read_crawled(tenant_id, source_id, version, key, content_type, pages, **options):
        asked.append((key.rsplit("/", 1)[1].endswith(".pdf"), list(pages), options["max_pages"]))
        return [RichPage(n, f"Gemini read page {n} of the price list.", []) for n in pages]

    result = pipeline.rich_pages(
        in_tenant, uuid.UUID(source["id"]), 1, [2, 3], core=fake_core.client(),
        storage=storage, read_crawled=read_crawled, indexer=Indexer(embedder=FakeEmbedder()),
    )  # fmt: skip

    assert result == "ready"
    assert asked == [(True, [1, 2], 20)]  # page numbers within the file
    rows = {row[1]: (row[2], row[3]) for row in stored(in_tenant)}
    assert rows[2] == (
        "https://example.com/files/Price%20List.pdf#page=1",
        "Gemini read page 1 of the price list.",
    )
    assert rows[3][1] == "Gemini read page 2 of the price list."
