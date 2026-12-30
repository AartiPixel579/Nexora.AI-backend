"""Knowledge sources for dashboard users (B13).

"Done when": upload -> approve -> job queued works, and unapproved sources are never
ingested (the worker side of that is in test_knowledge_internal.py).
Files go to the real file storage (SeaweedFS); jobs are recorded (fixture sent_jobs).
"""

import pytest
from django.conf import settings

from knowledge import storage
from tests.conftest import (
    DOCX_BYTES,
    PDF_BYTES,
    make_source,
    reload,
    source_by_id,
    update_source,
)

pytestmark = pytest.mark.django_db

SOURCES = "/v1/knowledge-sources"
INGEST = "ingestion.ingest_source"
DELETE = "ingestion.delete_source"


def error(response) -> dict:
    return response.json()["error"]


def ask_upload_url(client, size=None, content_type=storage.PDF, name="Price list.pdf"):
    size = len(PDF_BYTES) if size is None else size
    body = {"file_name": name, "content_type": content_type, "size_bytes": size}
    return client.post(f"{SOURCES}/upload-url", body, format="json")


# ---------------------------------------------------------------------
# The whole flow ("Done when")
# ---------------------------------------------------------------------
def test_upload_then_approve_queues_exactly_one_job(
    tenant_a, login_as, files, sent_jobs, django_capture_on_commit_callbacks
):
    editor = login_as(tenant_a.users["knowledge_editor"])
    admin = login_as(tenant_a.users["admin"])

    # 1. Ask for an upload link, 2. upload the file to it (straight to storage)
    link = ask_upload_url(editor).json()
    files.tenants.add(tenant_a.tenant.id)
    assert files.put_with_upload_url(link["upload_url"], PDF_BYTES, storage.PDF) == 200

    # 3. Create the source: it waits for approval and nothing is queued
    with django_capture_on_commit_callbacks(execute=True):
        created = editor.post(
            SOURCES,
            {"type": "file", "name": "Price list", "object_key": link["object_key"]},
            format="json",
        )
    assert created.status_code == 201, created.content
    source = created.json()
    assert source["status"] == "pending"
    assert source["version"] == 1
    assert source["active_version"] is None
    assert source["file_name"] == "Price_list.pdf"
    assert source["content_type"] == storage.PDF
    assert source["size_bytes"] == len(PDF_BYTES)
    assert source["created_by"]["id"] == str(tenant_a.users["knowledge_editor"].id)
    assert sent_jobs == []

    # The file moved from uploads/ to the source's folder
    row = source_by_id(tenant_a, source["id"])
    assert row.object_key == (
        f"tenants/{tenant_a.tenant.id}/sources/{source['id']}/originals/v1/Price_list.pdf"
    )
    assert files.read(row.object_key) == PDF_BYTES
    assert not files.exists(link["object_key"])

    # 4. An admin approves: exactly one job, with the contract's name, kwargs and queue
    #    (the tenant's first upload goes to the priority queue, decision 0015)
    with django_capture_on_commit_callbacks(execute=True):
        approved = admin.post(f"{SOURCES}/{source['id']}/approve")
    assert approved.status_code == 200, approved.content
    assert approved.json()["status"] == "approved"
    assert approved.json()["approved_by"]["id"] == str(tenant_a.users["admin"].id)
    assert approved.json()["approved_at"] is not None
    assert sent_jobs == [
        (
            INGEST,
            {"tenant_id": str(tenant_a.tenant.id), "source_id": source["id"], "version": 1},
            "ingestion-priority",
        )
    ]


def test_a_website_waits_for_approval_and_nothing_is_queued(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        response = login_as(tenant_a.owner).post(
            SOURCES,
            {"type": "url", "name": "Help centre", "url": "https://example.com/help"},
            format="json",
        )

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "pending"
    assert body["url"] == "https://example.com/help"
    assert body["file_name"] is None
    assert sent_jobs == []


def test_a_job_is_only_sent_after_the_database_saved(tenant_a, login_as, sent_jobs):
    # Without running the commit callbacks (= the transaction never committed)
    source = make_source(tenant_a)

    response = login_as(tenant_a.owner).post(f"{SOURCES}/{source.id}/approve")

    assert response.status_code == 200
    assert sent_jobs == []


def test_if_redis_is_down_the_approval_still_succeeds(
    tenant_a, login_as, monkeypatch, django_capture_on_commit_callbacks
):
    from knowledge import jobs

    def broken(*args, **kwargs):
        raise ConnectionError("Redis is down")

    monkeypatch.setattr(jobs.celery_app, "send_task", broken)
    source = make_source(tenant_a)

    with django_capture_on_commit_callbacks(execute=True):
        response = login_as(tenant_a.owner).post(f"{SOURCES}/{source.id}/approve")

    assert response.status_code == 200  # the error is only logged
    assert reload(source).status == "approved"


# ---------------------------------------------------------------------
# Upload links
# ---------------------------------------------------------------------
def test_upload_url_is_in_the_tenants_own_folder(tenant_a, login_as):
    response = ask_upload_url(login_as(tenant_a.owner), name="C:\\Docs\\Price list (2026).PDF")

    assert response.status_code == 200
    body = response.json()
    prefix = f"tenants/{tenant_a.tenant.id}/uploads/"
    assert body["object_key"].startswith(prefix)
    assert body["object_key"].endswith("/Price_list_2026.pdf")
    assert body["expires_in"] == settings.KNOWLEDGE_UPLOAD_URL_SECONDS
    assert body["upload_url"].startswith(settings.S3_PUBLIC_ENDPOINT_URL)


def test_upload_url_only_accepts_the_announced_size_and_type(tenant_a, login_as, files):
    link = ask_upload_url(login_as(tenant_a.owner), size=len(PDF_BYTES)).json()
    files.tenants.add(tenant_a.tenant.id)

    assert files.put_with_upload_url(link["upload_url"], PDF_BYTES + b"more", storage.PDF) == 403
    assert files.put_with_upload_url(link["upload_url"], PDF_BYTES, "text/html") == 403
    assert not files.exists(link["object_key"])


@pytest.mark.parametrize(
    "body",
    [
        {"file_name": "notes.txt", "content_type": "text/plain", "size_bytes": 10},
        {"file_name": "", "content_type": storage.PDF, "size_bytes": 10},
        {"file_name": "a.pdf", "content_type": storage.PDF, "size_bytes": 0},
        {"file_name": "a.pdf", "content_type": storage.PDF, "size_bytes": 25 * 1024 * 1024 + 1},
    ],
    ids=["wrong type", "no name", "empty", "too large"],
)
def test_upload_url_checks_the_request(tenant_a, login_as, body):
    response = login_as(tenant_a.owner).post(f"{SOURCES}/upload-url", body, format="json")

    assert response.status_code == 400
    assert error(response)["code"] == "validation_error"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("guide.pdf", "guide.pdf"),
        ("../../etc/passwd", "passwd.pdf"),
        ("C:\\Users\\me\\Hand book.PDF", "Hand_book.pdf"),
        ("....pdf", "document.pdf"),
        ("über ätzend.pdf", "ber_tzend.pdf"),
    ],
)
def test_file_names_are_made_safe(given, expected):
    assert storage.safe_file_name(given, storage.PDF) == expected


def test_a_docx_keeps_its_extension():
    assert storage.safe_file_name("Policy.docx", storage.DOCX) == "Policy.docx"


# ---------------------------------------------------------------------
# Tables and pictures (decision 0041)
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("given", "content_type", "expected"),
    [
        ("Prices 2026.csv", storage.CSV, "Prices_2026.csv"),
        ("Plans.XLSX", storage.XLSX, "Plans.xlsx"),
        ("Menu.png", storage.PNG, "Menu.png"),
        ("Shop front.JPEG", storage.JPEG, "Shop_front.jpg"),
        ("shop.jpg", storage.JPEG, "shop.jpg"),
        ("map.webp", storage.WEBP, "map.webp"),
    ],
)
def test_tables_and_pictures_get_their_extension(given, content_type, expected):
    assert storage.safe_file_name(given, content_type) == expected


TABLE_AND_PICTURE_BYTES = {
    storage.CSV: b"Plan,Price\nBasic,499\n",
    storage.XLSX: b"PK\x03\x04 spreadsheet",
    storage.PNG: b"\x89PNG\r\n\x1a\n picture",
    storage.JPEG: b"\xff\xd8\xff\xe0 picture",
    storage.WEBP: b"RIFF\x10\x00\x00\x00WEBPVP8 picture",
}


@pytest.mark.parametrize("content_type", list(TABLE_AND_PICTURE_BYTES))
def test_tables_and_pictures_can_be_added(tenant_a, login_as, files, content_type):
    data = TABLE_AND_PICTURE_BYTES[content_type]
    owner = login_as(tenant_a.owner)
    assert ask_upload_url(owner, size=len(data), content_type=content_type).status_code == 200
    key = files.upload(tenant_a, data, content_type)

    response = create_file(owner, key)

    assert response.status_code == 201, response.json()
    assert response.json()["content_type"] == content_type


@pytest.mark.parametrize(
    ("content_type", "data"),
    [
        (storage.CSV, b"Plan,Price\x00\x00 binary"),
        (storage.XLSX, b"%PDF-1.7 not a spreadsheet"),
        (storage.PNG, b"\xff\xd8\xff a JPEG called PNG"),
        (storage.WEBP, b"RIFF\x10\x00\x00\x00WAVEfmt a sound file"),
    ],
)
def test_a_table_or_picture_must_match_its_type(tenant_a, login_as, files, content_type, data):
    key = files.upload(tenant_a, data, content_type)

    response = create_file(login_as(tenant_a.owner), key)

    assert response.status_code == 400
    assert error(response)["details"]["object_key"] == [
        "The file's content does not match its type."
    ]


def test_pictures_are_at_most_10_mb(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    too_big = settings.KNOWLEDGE_MAX_IMAGE_BYTES + 1

    response = ask_upload_url(owner, size=too_big, content_type=storage.PNG, name="a.png")

    assert response.status_code == 400
    assert error(response)["details"]["size_bytes"] == ["The file is too large (at most 10 MB)."]
    assert ask_upload_url(owner, size=too_big, content_type=storage.XLSX).status_code == 200


# ---------------------------------------------------------------------
# Creating sources: checks
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        {"type": "url", "name": "Help"},
        {"type": "url", "name": "Help", "url": "ftp://example.com/files"},
        {"type": "url", "name": "Help", "url": "not a url"},
        {"type": "url", "name": "", "url": "https://example.com"},
        {"type": "url", "name": "Help", "url": "https://example.com", "object_key": "x"},
        {"type": "file", "name": "Guide"},
        {"type": "learned_answer", "name": "Answer"},
        {"name": "No type", "url": "https://example.com"},
    ],
    ids=[
        "url missing",
        "ftp",
        "not a url",
        "empty name",
        "url with object_key",
        "file without object_key",
        "learned answers are created by the system",
        "no type",
    ],
)
def test_create_checks_the_request(tenant_a, login_as, body):
    response = login_as(tenant_a.owner).post(SOURCES, body, format="json")

    assert response.status_code == 400
    assert error(response)["code"] == "validation_error"


def create_file(client, object_key):
    return client.post(
        SOURCES, {"type": "file", "name": "Guide", "object_key": object_key}, format="json"
    )


def test_a_docx_can_be_added(tenant_a, login_as, files):
    key = files.upload(tenant_a, DOCX_BYTES, storage.DOCX)

    response = create_file(login_as(tenant_a.owner), key)

    assert response.status_code == 201, response.content
    assert response.json()["content_type"] == storage.DOCX


def test_another_tenants_upload_cannot_be_used(tenant_a, tenant_b, login_as, files):
    key_of_b = files.upload(tenant_b)

    response = create_file(login_as(tenant_a.owner), key_of_b)

    assert response.status_code == 400
    assert error(response)["details"]["object_key"] == ["This upload does not exist."]
    assert files.exists(key_of_b)  # untouched


@pytest.mark.parametrize(
    "object_key",
    ["../secret", "tenants/x/uploads/y/z.pdf", "sources/abc.pdf", ""],
)
def test_made_up_keys_are_refused(tenant_a, login_as, object_key):
    response = create_file(login_as(tenant_a.owner), object_key)

    assert response.status_code == 400


def test_a_file_that_was_never_uploaded_is_refused(tenant_a, login_as):
    key = storage.upload_key(tenant_a.tenant.id, "guide.pdf")

    response = create_file(login_as(tenant_a.owner), key)

    assert response.status_code == 400
    assert "upload it again" in error(response)["details"]["object_key"][0]


def test_a_file_that_is_not_really_a_pdf_is_refused(tenant_a, login_as, files):
    key = files.upload(tenant_a, b"<html>not a pdf</html>", storage.PDF)

    response = create_file(login_as(tenant_a.owner), key)

    assert response.status_code == 400
    assert error(response)["details"]["object_key"] == [
        "The file's content does not match its type."
    ]


def test_a_file_stored_with_another_type_is_refused(tenant_a, login_as, files):
    key = files.upload(tenant_a, PDF_BYTES, "text/plain")

    response = create_file(login_as(tenant_a.owner), key)

    assert response.status_code == 400


def test_a_file_larger_than_the_limit_is_refused(tenant_a, login_as, files, settings):
    settings.KNOWLEDGE_MAX_UPLOAD_BYTES = 10
    key = files.upload(tenant_a, PDF_BYTES)

    response = create_file(login_as(tenant_a.owner), key)

    assert response.status_code == 400
    assert error(response)["details"]["object_key"] == ["The file is too large."]


# ---------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------
def test_list_shows_only_this_tenants_sources_newest_first(tenant_a, tenant_b, login_as):
    older = make_source(tenant_a, name="Older")
    newer = make_source(tenant_a, name="Newer")
    make_source(tenant_b, name="Not mine")

    response = login_as(tenant_a.users["viewer"]).get(SOURCES)

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body["items"]] == [str(newer.id), str(older.id)]
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["page_size"] == 20


def test_list_can_filter_by_status_and_type(tenant_a, login_as, files):
    make_source(tenant_a, name="Pending site")
    make_source(tenant_a, name="Ready site", status="ready", active_version=1)
    make_source(
        tenant_a, name="Doc", type="file", url=None, object_key="tenants/x/y.pdf", status="ready"
    )
    client = login_as(tenant_a.owner)

    ready = client.get(SOURCES, {"status": "ready"}).json()["items"]
    sites = client.get(SOURCES, {"type": "url"}).json()["items"]
    both = client.get(SOURCES, {"status": "ready", "type": "url"}).json()["items"]

    assert sorted(item["name"] for item in ready) == ["Doc", "Ready site"]
    assert sorted(item["name"] for item in sites) == ["Pending site", "Ready site"]
    assert [item["name"] for item in both] == ["Ready site"]


def test_list_can_be_searched_by_name_address_or_file(tenant_a, tenant_b, login_as, files):
    """Decision 0038: words in the name, website address or file name, any case."""
    make_source(tenant_a, name="Help centre", url="https://www.acme.com/help")
    make_source(
        tenant_a,
        name="Prices",
        type="file",
        url=None,
        file_name="price-list-2026.pdf",
        object_key="tenants/x/p.pdf",
    )
    make_source(tenant_b, name="Help for B")  # another company
    client = login_as(tenant_a.owner)

    def found(search, **more):
        items = client.get(SOURCES, {"search": search, **more}).json()["items"]
        return sorted(item["name"] for item in items)

    assert found("HELP") == ["Help centre"]
    assert found("acme.com") == ["Help centre"]
    assert found("price-list") == ["Prices"]
    assert found("help", type="file") == []
    assert found(" ") == ["Help centre", "Prices"]
    assert client.get(SOURCES, {"search": "x" * 201}).status_code == 400


@pytest.mark.parametrize("query", [{"status": "unknown"}, {"type": "pdf"}, {"page_size": 101}])
def test_list_checks_the_filters(tenant_a, login_as, query):
    response = login_as(tenant_a.owner).get(SOURCES, query)

    assert response.status_code == 400


def test_another_tenants_source_is_not_found(tenant_a, tenant_b, login_as):
    source_of_b = make_source(tenant_b)
    client = login_as(tenant_a.owner)

    for response in (
        client.get(f"{SOURCES}/{source_of_b.id}"),
        client.patch(f"{SOURCES}/{source_of_b.id}", {"name": "Mine now"}, format="json"),
        client.post(
            f"{SOURCES}/{source_of_b.id}/requests",
            {"kind": "delete", "reason": "x"},
            format="json",
        ),
        client.post(f"{SOURCES}/{source_of_b.id}/approve"),
    ):
        assert response.status_code == 404
        assert error(response)["code"] == "not_found"
    assert reload(source_of_b).name == "Help centre"
    assert reload(source_of_b).status == "pending"


def test_the_response_has_every_field_of_the_contract(tenant_a, login_as):
    source = make_source(tenant_a)

    body = login_as(tenant_a.owner).get(f"{SOURCES}/{source.id}").json()

    assert set(body) == {
        "id",
        "type",
        "name",
        "url",
        "file_name",
        "content_type",
        "size_bytes",
        "status",
        "status_detail",
        "version",
        "active_version",
        "chunk_count",
        "pages_total",
        "pages_ready",
        "pages_failed",
        "created_by",
        "created_at",
        "approved_by",
        "approved_at",
        "rejected_reason",
        "last_ingested_at",
        "version_added_by",
        "version_added_at",
        "version_review",
        "version_reviewed_by",
        "version_reviewed_at",
        "last_request",
        "deleted_at",
        "removed_after",
        "can_restore",
    }


# ---------------------------------------------------------------------
# Changing and deleting
# ---------------------------------------------------------------------
def test_rename_and_change_the_url_while_pending(tenant_a, login_as):
    source = make_source(tenant_a)

    response = login_as(tenant_a.owner).patch(
        f"{SOURCES}/{source.id}",
        {"name": "Support site", "url": "https://example.com/support"},
        format="json",
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Support site"
    assert response.json()["url"] == "https://example.com/support"


@pytest.mark.parametrize(
    "status", ["approved", "ingesting", "partially_ready", "ready", "failed", "rejected"]
)
def test_the_url_cannot_change_after_review(tenant_a, login_as, status):
    source = make_source(tenant_a, status=status)

    response = login_as(tenant_a.owner).patch(
        f"{SOURCES}/{source.id}", {"url": "https://evil.example"}, format="json"
    )

    assert response.status_code == 409
    assert error(response)["code"] == "conflict"
    assert reload(source).url == "https://example.com/help"


def test_a_ready_source_can_still_be_renamed(tenant_a, login_as):
    source = make_source(tenant_a, status="ready")

    response = login_as(tenant_a.owner).patch(
        f"{SOURCES}/{source.id}", {"name": "New name"}, format="json"
    )

    assert response.status_code == 200
    assert reload(source).name == "New name"


def test_a_document_has_no_url_to_change(tenant_a, login_as):
    source = make_source(tenant_a, type="file", url=None, object_key="tenants/x/y.pdf")

    response = login_as(tenant_a.owner).patch(
        f"{SOURCES}/{source.id}", {"url": "https://example.com"}, format="json"
    )

    assert response.status_code == 400


def test_patch_needs_at_least_one_field(tenant_a, login_as):
    source = make_source(tenant_a)

    response = login_as(tenant_a.owner).patch(f"{SOURCES}/{source.id}", {}, format="json")

    assert response.status_code == 400


def test_delete_needs_a_reason_and_an_approval_then_queues_the_deletion(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks
):
    source = make_source(tenant_a, status="ready", active_version=1)
    editor = login_as(tenant_a.users["knowledge_editor"])

    asked = editor.post(
        f"{SOURCES}/{source.id}/requests",
        {"kind": "delete", "reason": "Old price list"},
        format="json",
    )

    assert asked.status_code == 201, asked.content
    assert asked.json()["status"] == "ready"  # nothing happens before the approval
    waiting = asked.json()["last_request"]
    assert (waiting["kind"], waiting["state"], waiting["reason"]) == (
        "delete",
        "pending",
        "Old price list",
    )
    assert sent_jobs == []

    with django_capture_on_commit_callbacks(execute=True):
        approved = login_as(tenant_a.owner).post(
            f"{SOURCES}/{source.id}/requests/{waiting['id']}/approve"
        )

    assert approved.status_code == 200, approved.content
    assert approved.json()["status"] == "deleting"
    assert approved.json()["last_request"]["state"] == "approved"
    assert reload(source) is not None  # the worker marks it deleted later
    assert sent_jobs == [
        (DELETE, {"tenant_id": str(tenant_a.tenant.id), "source_id": str(source.id)}, "ingestion")
    ]


def test_a_delete_request_without_a_reason_is_refused(tenant_a, login_as):
    source = make_source(tenant_a, status="ready")

    response = login_as(tenant_a.owner).post(
        f"{SOURCES}/{source.id}/requests", {"kind": "delete", "reason": ""}, format="json"
    )

    assert response.status_code == 400


def test_a_source_being_deleted_cannot_be_renamed(tenant_a, login_as):
    source = make_source(tenant_a, status="deleting")

    response = login_as(tenant_a.owner).patch(
        f"{SOURCES}/{source.id}", {"name": "x"}, format="json"
    )

    assert response.status_code == 409


# ---------------------------------------------------------------------
# Review: approve and reject
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "status", ["approved", "ingesting", "ready", "failed", "rejected", "deleting"]
)
def test_only_pending_sources_can_be_approved_or_rejected(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks, status
):
    source = make_source(tenant_a, status=status)
    client = login_as(tenant_a.owner)

    with django_capture_on_commit_callbacks(execute=True):
        approve = client.post(f"{SOURCES}/{source.id}/approve")
        reject = client.post(f"{SOURCES}/{source.id}/reject", {"reason": "No"}, format="json")

    assert approve.status_code == 409
    assert reject.status_code == 409
    assert reload(source).status == status
    assert sent_jobs == []


def test_reject_keeps_the_reason_and_queues_nothing(
    tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks
):
    source = make_source(tenant_a)

    with django_capture_on_commit_callbacks(execute=True):
        response = login_as(tenant_a.users["admin"]).post(
            f"{SOURCES}/{source.id}/reject",
            {"reason": "This page is outdated."},
            format="json",
        )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["rejected_reason"] == "This page is outdated."
    assert sent_jobs == []


def test_reject_needs_a_reason(tenant_a, login_as):
    source = make_source(tenant_a)

    response = login_as(tenant_a.owner).post(f"{SOURCES}/{source.id}/reject", {}, format="json")

    assert response.status_code == 400
    assert reload(source).status == "pending"


# ---------------------------------------------------------------------
# New versions
# ---------------------------------------------------------------------
def test_crawl_a_website_again(tenant_a, login_as, sent_jobs, django_capture_on_commit_callbacks):
    source = make_source(
        tenant_a,
        status="ready",
        version=1,
        active_version=1,
        chunk_count=12,
        approved_by=tenant_a.owner,
    )
    client = login_as(tenant_a.owner)

    response = client.post(f"{SOURCES}/{source.id}/new-version", {}, format="json")

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "pending"
    assert body["version"] == 2
    assert body["active_version"] == 1  # the chatbot keeps using version 1 meanwhile
    assert body["chunk_count"] is None  # counters belong to the new version (0015)
    assert body["approved_by"] is None

    # ...and it needs approval again before anything is ingested
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"{SOURCES}/{source.id}/approve")
    assert sent_jobs[0][1]["version"] == 2


def test_new_version_of_a_document(tenant_a, login_as, files):
    first = files.upload(tenant_a, PDF_BYTES, name="guide.pdf")
    client = login_as(tenant_a.owner)
    source_id = create_file(client, first).json()["id"]
    update_source(tenant_a, source_id, status="ready")
    second = files.upload(tenant_a, DOCX_BYTES, storage.DOCX, name="guide v2.docx")

    response = client.post(
        f"{SOURCES}/{source_id}/new-version", {"object_key": second}, format="json"
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["version"] == 2
    assert body["file_name"] == "guide_v2.docx"
    assert body["content_type"] == storage.DOCX
    row = source_by_id(tenant_a, source_id)
    assert row.object_key.endswith(f"/sources/{source_id}/originals/v2/guide_v2.docx")
    assert files.read(row.object_key) == DOCX_BYTES


def test_a_new_document_version_needs_the_new_file(tenant_a, login_as):
    source = make_source(tenant_a, type="file", url=None, object_key="k", status="ready")

    response = login_as(tenant_a.owner).post(f"{SOURCES}/{source.id}/new-version", {})

    assert response.status_code == 400


def test_a_website_needs_an_empty_body(tenant_a, login_as):
    source = make_source(tenant_a, status="ready")

    response = login_as(tenant_a.owner).post(
        f"{SOURCES}/{source.id}/new-version", {"object_key": "x"}, format="json"
    )

    assert response.status_code == 400


@pytest.mark.parametrize("status", ["pending", "approved", "ingesting", "deleting"])
def test_no_new_version_while_one_is_in_progress(tenant_a, login_as, status):
    source = make_source(tenant_a, status=status)

    response = login_as(tenant_a.owner).post(f"{SOURCES}/{source.id}/new-version", {})

    assert response.status_code == 409
    assert reload(source).version == 1


@pytest.mark.parametrize("status", ["failed", "rejected"])
def test_a_failed_or_rejected_source_can_be_tried_again(tenant_a, login_as, status):
    source = make_source(tenant_a, status=status, status_detail="Site down", rejected_reason="Old")

    response = login_as(tenant_a.owner).post(f"{SOURCES}/{source.id}/new-version", {})

    assert response.status_code == 200
    assert response.json()["status_detail"] is None
    assert response.json()["rejected_reason"] is None
