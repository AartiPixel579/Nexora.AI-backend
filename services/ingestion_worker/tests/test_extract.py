"""Extracting an uploaded file: storage checks + the extraction process (real storage)."""

from __future__ import annotations

import uuid

import pytest
from django.test import override_settings

from ingestion.extract import extract_file
from ingestion.extraction.base import DOCX, PDF, ExtractionError
from tests.documents import digital_page, make_docx, make_pdf


def upload(storage, key: str, data: bytes) -> str:
    storage.client.put_object(Bucket=storage.bucket, Key=key, Body=data)
    return key


SOURCE = uuid.UUID("11111111-1111-4111-8111-111111111111")


def upload_key(tenant_id, name="file", source=SOURCE) -> str:
    """Where core-service (B13) stores uploads."""
    return f"tenants/{tenant_id}/sources/{source}/originals/v1/{name}"


@pytest.mark.parametrize("fast_engine", ["pymupdf", "pypdfium2"])
def test_pdf_is_extracted_in_its_own_process(storage, tenant_id, tmp_path, settings, fast_engine):
    settings.EXTRACTION_STRATEGY = "fast"
    settings.EXTRACTION_FAST_ENGINE = fast_engine
    data = make_pdf(tmp_path / "a.pdf", digital_page, digital_page).read_bytes()
    key = upload(storage, upload_key(tenant_id, "a.pdf"), data)

    result = extract_file(tenant_id, SOURCE, key, PDF, storage=storage)

    assert result.markdown.startswith("<!-- page 1 -->\n\nRefund policy")
    assert "<!-- page 2 -->" in result.markdown
    assert result.report["page_count"] == 2
    assert result.report["pages_per_engine"] == {fast_engine: 2}


def test_docx_is_extracted_with_docling(storage, tenant_id, tmp_path):
    key = upload(
        storage, upload_key(tenant_id, "a.docx"), make_docx(tmp_path / "a.docx").read_bytes()
    )

    result = extract_file(tenant_id, SOURCE, key, DOCX, storage=storage)

    assert "Refund policy" in result.markdown and "10 EUR" in result.markdown
    assert result.report["pages_per_engine"] == {"docling": 1}


def test_file_of_another_tenant_is_never_read(storage, tenant_id, tmp_path):
    other = uuid.uuid4()
    key = upload(
        storage, upload_key(other), make_pdf(tmp_path / "a.pdf", digital_page).read_bytes()
    )
    try:
        with pytest.raises(ExtractionError, match="could not be found"):
            extract_file(tenant_id, SOURCE, key, PDF, storage=storage)
    finally:
        storage.delete_tenant(other)


def test_file_of_another_source_is_never_read(storage, tenant_id, tmp_path):
    data = make_pdf(tmp_path / "a.pdf", digital_page).read_bytes()
    key = upload(storage, upload_key(tenant_id, source=uuid.uuid4()), data)

    with pytest.raises(ExtractionError, match="could not be found"):
        extract_file(tenant_id, SOURCE, key, PDF, storage=storage)


def test_missing_file(storage, tenant_id):
    with pytest.raises(ExtractionError, match="could not be found"):
        extract_file(tenant_id, SOURCE, upload_key(tenant_id), PDF, storage=storage)


@override_settings(EXTRACTION_MAX_FILE_BYTES=100)
def test_file_too_large(storage, tenant_id):
    key = upload(storage, upload_key(tenant_id), b"%PDF-" + b"x" * 200)

    with pytest.raises(ExtractionError, match="larger than"):
        extract_file(tenant_id, SOURCE, key, PDF, storage=storage)


def test_file_content_must_match_its_type(storage, tenant_id):
    key = upload(storage, upload_key(tenant_id), b"<html>not a pdf</html>")

    with pytest.raises(ExtractionError, match="not a valid PDF"):
        extract_file(tenant_id, SOURCE, key, PDF, storage=storage)


def test_unsupported_type(storage, tenant_id):
    with pytest.raises(ExtractionError, match="not supported"):
        extract_file(tenant_id, SOURCE, upload_key(tenant_id), "image/png", storage=storage)


@override_settings(EXTRACTION_STRATEGY="fast")
def test_errors_inside_the_process_come_back_as_plain_messages(storage, tenant_id):
    key = upload(storage, upload_key(tenant_id), b"%PDF-1.7 broken")

    with pytest.raises(ExtractionError, match="not a readable PDF"):
        extract_file(tenant_id, SOURCE, key, PDF, storage=storage)
