"""Raw pages in the real file storage (SeaweedFS from docker-compose)."""

import uuid
from datetime import UTC, datetime

import pytest

from ingestion.fetcher import Page
from ingestion.storage import RawStorage, source_prefix, version_prefix


def page(url="https://example.com/help", body=b"<h1>Help</h1>", content_type="text/html"):
    return Page(
        url=url,
        final_url=url,
        status_code=200,
        content_type=content_type,
        body=body,
        fetched_at=datetime(2026, 12, 5, tzinfo=UTC),
    )


def keys(storage: RawStorage, prefix: str) -> list[str]:
    result = storage.client.list_objects_v2(Bucket=storage.bucket, Prefix=prefix)
    return sorted(item["Key"] for item in result.get("Contents", []))


def test_layout_is_tenant_source_version():
    tenant, source = uuid.uuid4(), uuid.uuid4()

    assert version_prefix(tenant, source, 2) == f"tenants/{tenant}/sources/{source}/v2/"


@pytest.mark.parametrize("bad", ["../other", "tenants/x", ""])
def test_ids_must_be_uuids(bad):
    with pytest.raises(ValueError):
        source_prefix(bad, uuid.uuid4())


@pytest.mark.parametrize("bad", [0, -1, "2"])
def test_version_must_be_a_positive_whole_number(bad):
    with pytest.raises(ValueError):
        version_prefix(uuid.uuid4(), uuid.uuid4(), bad)


def test_save_crawl_stores_pages_and_manifest(storage, tenant_id):
    source = uuid.uuid4()

    manifest = storage.save_crawl(
        tenant_id,
        source,
        1,
        "https://example.com/help",
        [page(), page("https://example.com/notes.txt", b"plain", "text/plain")],
    )

    prefix = version_prefix(tenant_id, source, 1)
    stored = keys(storage, prefix)
    assert f"{prefix}manifest.json" in stored
    assert len(stored) == 3
    assert manifest["page_count"] == 2
    assert storage.read_manifest(tenant_id, source, 1) == manifest

    entry = manifest["pages"][0]
    assert entry["key"].startswith(f"{prefix}raw/") and entry["key"].endswith(".html")
    assert manifest["pages"][1]["key"].endswith(".txt")
    body = storage.client.get_object(Bucket=storage.bucket, Key=entry["key"])["Body"].read()
    assert body == b"<h1>Help</h1>"


def test_running_the_same_version_again_replaces_old_pages(storage, tenant_id):
    source = uuid.uuid4()
    storage.save_crawl(
        tenant_id, source, 1, "https://example.com/", [page("https://example.com/a")]
    )

    storage.save_crawl(
        tenant_id, source, 1, "https://example.com/", [page("https://example.com/b")]
    )

    manifest = storage.read_manifest(tenant_id, source, 1)
    assert [p["url"] for p in manifest["pages"]] == ["https://example.com/b"]
    assert len(keys(storage, version_prefix(tenant_id, source, 1))) == 2


def test_versions_are_kept_apart(storage, tenant_id):
    source = uuid.uuid4()
    storage.save_crawl(tenant_id, source, 1, "https://example.com/", [page()])
    storage.save_crawl(tenant_id, source, 2, "https://example.com/", [page()])

    assert keys(storage, version_prefix(tenant_id, source, 1))
    assert keys(storage, version_prefix(tenant_id, source, 2))


def test_delete_source_removes_all_versions_only_of_that_source(storage, tenant_id):
    gone, kept = uuid.uuid4(), uuid.uuid4()
    for version in (1, 2):
        storage.save_crawl(tenant_id, gone, version, "https://example.com/", [page()])
    storage.save_crawl(tenant_id, kept, 1, "https://example.com/", [page()])

    deleted = storage.delete_source(tenant_id, gone)

    assert deleted == 4  # 2 versions x (1 page + manifest)
    assert keys(storage, source_prefix(tenant_id, gone)) == []
    assert keys(storage, source_prefix(tenant_id, kept))


def test_delete_tenant_does_not_touch_other_tenants(storage, tenant_id):
    other = uuid.uuid4()
    storage.save_crawl(tenant_id, uuid.uuid4(), 1, "https://example.com/", [page()])
    storage.save_crawl(other, uuid.uuid4(), 1, "https://example.com/", [page()])
    try:
        storage.delete_tenant(tenant_id)

        assert keys(storage, f"tenants/{tenant_id}/") == []
        assert keys(storage, f"tenants/{other}/")
    finally:
        storage.delete_tenant(other)


def test_deleting_nothing_is_fine(storage, tenant_id):
    assert storage.delete_tenant(tenant_id) == 0


@pytest.mark.parametrize(
    "prefix", ["", "tenants/", "other/", "tenants/abc/", "tenants/" + "0" * 36 + "/"]
)
def test_only_folders_inside_one_tenant_can_be_deleted(storage, prefix):
    with pytest.raises(ValueError):
        storage.delete_prefix(prefix)
