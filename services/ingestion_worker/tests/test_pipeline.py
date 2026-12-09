"""The ingestion steps from docs/contracts/celery-tasks.md, with a fake core."""

import uuid

import pytest
from celery.exceptions import SoftTimeLimitExceeded

from ingestion import pipeline
from ingestion.core_client import CoreUnavailable
from ingestion.pages import CrawlError
from ingestion.storage import version_prefix
from tests.conftest import make_source
from tests.test_storage import keys, page


def fetch_ok(url, crawl):
    return [page(url)]


def run(tenant_id, fake_core, storage, source, version=None, fetch=fetch_ok):
    return pipeline.ingest_source(
        tenant_id,
        uuid.UUID(source["id"]),
        version or source["version"],
        core=fake_core.client(),
        storage=storage,
        fetch=fetch,
    )


def test_url_source_is_crawled_and_saved(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4(), version=2))
    seen = {}

    def fetch(url, crawl):
        seen.update(url=url, crawl=crawl)
        return [page(url)]

    assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "raw_pages_saved"

    assert seen == {"url": source["url"], "crawl": {"max_pages": 200, "max_depth": 10}}
    assert fake_core.status_updates == [{"version": 2, "status": "ingesting"}]
    manifest = storage.read_manifest(in_tenant, uuid.UUID(source["id"]), 2)
    assert manifest["page_count"] == 1
    # "ready" is reported by B16 after chunking
    assert source["status"] == "ingesting"


def test_running_the_same_job_twice_is_safe(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4()))

    run(in_tenant, fake_core, storage, source)
    assert run(in_tenant, fake_core, storage, source) == "raw_pages_saved"

    assert len(keys(storage, version_prefix(in_tenant, uuid.UUID(source["id"]), 1))) == 2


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


def test_learned_answers_wait_for_b16(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4(), type="learned_answer", url=None, crawl=None))

    assert run(in_tenant, fake_core, storage, source) == "not_supported_yet"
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


def test_delete_source_removes_files_then_the_row(in_tenant, fake_core, storage):
    source = fake_core.add(make_source(uuid.uuid4(), status="deleting"))
    storage.save_crawl(in_tenant, uuid.UUID(source["id"]), 1, source["url"], [page()])

    result = pipeline.delete_source(
        in_tenant, uuid.UUID(source["id"]), core=fake_core.client(), storage=storage
    )

    assert result == "deleted"
    assert keys(storage, f"tenants/{in_tenant}/sources/{source['id']}/") == []
    assert fake_core.sources == {}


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


def test_delete_tenant_storage(in_tenant, storage):
    storage.save_crawl(in_tenant, uuid.uuid4(), 1, "https://example.com/", [page()])

    assert pipeline.delete_tenant_storage(in_tenant, storage=storage) == "deleted"
    assert keys(storage, f"tenants/{in_tenant}/") == []


def test_whole_flow_with_the_real_crawler(in_tenant, fake_core, storage, settings):
    from ingestion.crawl import crawl_site
    from tests.test_site import LocalSite
    from tests.test_site import page as html_page

    settings.CRAWL_REQUEST_DELAY_SECONDS = 0
    settings.CRAWL_JS_ENABLED = False
    pages = {
        "/": (200, "text/html", html_page("Home", ["/a"])),
        "/a": (200, "text/html", html_page("A")),
    }
    with LocalSite(pages) as site:
        source = fake_core.add(make_source(uuid.uuid4(), url=site.url("/")))

        def fetch(url, crawl):
            return crawl_site(url, crawl, test_hosts=[site.host])

        assert run(in_tenant, fake_core, storage, source, fetch=fetch) == "raw_pages_saved"

    manifest = storage.read_manifest(in_tenant, uuid.UUID(source["id"]), 1)
    assert manifest["page_count"] == 2
    assert {p["rendered"] for p in manifest["pages"]} == {False}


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

    assert run(in_tenant, fake_core, storage, source) == "text_extracted"

    prefix = version_prefix(in_tenant, uuid.UUID(source["id"]), 1)
    assert keys(storage, prefix) == [
        f"{prefix}extracted/document.md",
        f"{prefix}extracted/extraction.json",
    ]
    body = storage.client.get_object(Bucket=storage.bucket, Key=f"{prefix}extracted/document.md")
    assert body["Body"].read().decode().startswith("<!-- page 1 -->")
    assert source["status"] == "ingesting"  # B16 sets "ready"


def test_unreadable_file_is_reported_as_failed(in_tenant, fake_core, storage):
    source = fake_core.add(file_source(in_tenant, storage, b"not a pdf", "application/pdf"))

    assert run(in_tenant, fake_core, storage, source) == "failed"
    assert fake_core.status_updates[-1]["status_detail"] == "The file is not a valid PDF file."
