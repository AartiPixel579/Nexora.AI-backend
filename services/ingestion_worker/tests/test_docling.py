"""The Docling engine. DOCX needs no models; PDF tests need the models from the image."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ingestion.extraction.docling_engine import DoclingEngine, _runs
from tests.documents import digital_page, make_docx, make_pdf, scanned_page, table_page

MODELS = os.environ.get("DOCLING_ARTIFACTS_PATH", "")
needs_models = pytest.mark.skipif(
    not (MODELS and Path(MODELS).is_dir() and any(Path(MODELS).iterdir())),
    reason="Docling's models are not installed (they are in the worker image)",
)


@pytest.fixture(scope="module")
def engine():
    return DoclingEngine({"ocr_languages": ["en", "hi"], "artifacts_path": MODELS or None})


def test_neighbouring_pages_are_read_together():
    assert _runs([1, 2, 3, 7, 8, 10]) == [(1, 3), (7, 8), (10, 10)]


def test_docx_becomes_markdown_with_heading_and_table(engine, tmp_path):
    pages = engine.extract(make_docx(tmp_path / "policy.docx"), "docx")

    assert len(pages) == 1 and pages[0].number is None
    text = pages[0].markdown
    assert "Refund policy" in text
    assert "| Plan" in text and "10 EUR" in text  # the table stays a table


@needs_models
def test_pdf_table_becomes_a_markdown_table(engine, tmp_path):
    path = make_pdf(tmp_path / "prices.pdf", digital_page, table_page)

    pages = engine.extract(path, "pdf", [2])

    assert [p.number for p in pages] == [2]
    assert "|" in pages[0].markdown and "25 EUR" in pages[0].markdown


@needs_models
def test_scanned_page_is_read_with_ocr(engine, tmp_path):
    path = make_pdf(tmp_path / "scan.pdf", scanned_page)

    pages = engine.extract(path, "pdf", [1])

    assert "Refund" in pages[0].markdown
