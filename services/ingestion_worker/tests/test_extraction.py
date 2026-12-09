"""PDF analysis, the PyMuPDF engine and the per-page router (no Docling needed)."""

from __future__ import annotations

import pytest

from ingestion.extraction.base import Engine, ExtractedPage, ExtractionError, PageAnalyser
from ingestion.extraction.engines import ENGINES, load_engine
from ingestion.extraction.pymupdf_engine import PyMuPDFEngine
from ingestion.extraction.pypdfium2_engine import Pypdfium2Engine
from ingestion.extraction.router import extract_document, join_pages
from tests.documents import (
    digital_page,
    make_encrypted_pdf,
    make_pdf,
    scanned_page,
    table_page,
    two_column_page,
)


class FakeRich:
    """Stands in for Docling: records which pages it was asked for."""

    name = "fake_rich"

    def __init__(self):
        self.asked: list = []

    def supports(self, file_type):
        return True

    def extract(self, path, file_type, pages=None):
        self.asked.append(pages)
        numbers = pages or [None]
        return [ExtractedPage(n, f"rich text of page {n}", self.name, 0.5) for n in numbers]


@pytest.fixture
def mixed_pdf(tmp_path):
    return make_pdf(tmp_path / "mixed.pdf", digital_page, table_page, two_column_page, scanned_page)


FAST_ENGINES = [PyMuPDFEngine, Pypdfium2Engine]


def test_engines_are_found_by_name():
    assert set(ENGINES) == {"pymupdf", "pypdfium2", "docling"}
    for name in ("pymupdf", "pypdfium2"):
        engine = load_engine(name)
        assert isinstance(engine, Engine) and isinstance(engine, PageAnalyser)
    assert isinstance(load_engine("docling"), Engine)


def test_unknown_engine_is_a_clear_error():
    with pytest.raises(ValueError, match="Unknown extraction engine"):
        load_engine("nope")


def test_analysis_finds_tables_columns_and_scans(mixed_pdf):
    reasons = {info.number: info.reasons for info in PyMuPDFEngine().analyse(mixed_pdf)}

    assert reasons[1] == []
    assert "tables" in reasons[2]
    assert reasons[3] == ["columns"]
    assert reasons[4] == ["little_text"]


@pytest.mark.parametrize("engine_class", FAST_ENGINES)
def test_fast_engines_read_digital_pages_in_order(tmp_path, engine_class):
    path = make_pdf(tmp_path / "a.pdf", digital_page)

    page = engine_class().extract(path, "pdf")[0]

    assert page.number == 1 and page.engine == engine_class.name
    assert page.markdown.startswith("Refund policy\n\nOur refund policy: refunds are paid")


@pytest.mark.parametrize("engine_class", FAST_ENGINES)
def test_password_protected_pdf(tmp_path, engine_class):
    with pytest.raises(ExtractionError, match="password-protected"):
        engine_class().analyse(make_encrypted_pdf(tmp_path / "locked.pdf"))


@pytest.mark.parametrize("engine_class", FAST_ENGINES)
def test_broken_pdf(tmp_path, engine_class):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.7 this is not really a pdf")

    with pytest.raises(ExtractionError, match="not a readable PDF"):
        engine_class().page_count(path)


@pytest.mark.parametrize("engine_class", FAST_ENGINES)
def test_fast_engines_cannot_read_docx(engine_class):
    assert engine_class().supports("docx") is False


def test_pypdfium2_finds_columns_and_scans_but_not_tables(mixed_pdf):
    reasons = {info.number: info.reasons for info in Pypdfium2Engine().analyse(mixed_pdf)}

    assert reasons[1] == []
    assert reasons[2] == ["little_text"]  # the table is only found because it has little text
    assert reasons[3] == ["columns"]
    assert reasons[4] == ["little_text"]


def test_hybrid_sends_only_difficult_pages_to_the_rich_engine(mixed_pdf):
    rich = FakeRich()

    document = extract_document(
        mixed_pdf, "pdf", strategy="hybrid", fast=PyMuPDFEngine(), rich=rich, max_pages=500
    )

    assert rich.asked == [[2, 3, 4]]
    assert [p.engine for p in document.pages] == ["pymupdf", "fake_rich", "fake_rich", "fake_rich"]
    assert document.pages[2].reasons == ["columns"]
    assert document.report()["pages_per_engine"] == {"pymupdf": 1, "fake_rich": 3}


def test_fast_strategy_uses_only_the_fast_engine(mixed_pdf):
    rich = FakeRich()

    document = extract_document(
        mixed_pdf, "pdf", strategy="fast", fast=PyMuPDFEngine(), rich=rich, max_pages=500
    )

    assert rich.asked == []
    assert {p.engine for p in document.pages} == {"pymupdf"}


def test_rich_strategy_uses_only_the_rich_engine(mixed_pdf):
    rich = FakeRich()

    extract_document(
        mixed_pdf, "pdf", strategy="rich", fast=PyMuPDFEngine(), rich=rich, max_pages=500
    )

    assert rich.asked == [None]


def test_docx_always_goes_to_the_rich_engine(tmp_path):
    rich = FakeRich()
    path = tmp_path / "a.docx"
    path.write_bytes(b"PK")

    for strategy in ("hybrid", "fast"):
        extract_document(
            path, "docx", strategy=strategy, fast=PyMuPDFEngine(), rich=rich, max_pages=500
        )

    assert rich.asked == [None, None]


def test_too_many_pages(tmp_path):
    path = make_pdf(tmp_path / "long.pdf", *[digital_page] * 3)

    with pytest.raises(ExtractionError, match="more than 2 pages"):
        extract_document(
            path, "pdf", strategy="hybrid", fast=PyMuPDFEngine(), rich=FakeRich(), max_pages=2
        )


def test_document_without_any_text(tmp_path):
    path = make_pdf(tmp_path / "scan.pdf", scanned_page)

    with pytest.raises(ExtractionError, match="No text"):
        extract_document(
            path, "pdf", strategy="fast", fast=PyMuPDFEngine(), rich=FakeRich(), max_pages=5
        )


def test_page_markers_for_citations():
    pages = [
        ExtractedPage(2, "second", "x", 0),
        ExtractedPage(1, "first", "x", 0),
    ]
    pages.sort(key=lambda p: p.number)

    assert join_pages(pages) == "<!-- page 1 -->\n\nfirst\n\n<!-- page 2 -->\n\nsecond\n"


def test_docx_text_has_no_page_markers():
    assert join_pages([ExtractedPage(None, "# Title\n\ntext", "x", 0)]) == "# Title\n\ntext\n"


def test_unknown_strategy(mixed_pdf):
    with pytest.raises(ValueError):
        extract_document(
            mixed_pdf, "pdf", strategy="best", fast=PyMuPDFEngine(), rich=FakeRich(), max_pages=5
        )
