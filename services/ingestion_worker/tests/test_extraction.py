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
    assert set(ENGINES) == {"pymupdf", "pypdfium2", "docling", "gemini", "table"}
    for name in ("pymupdf", "pypdfium2"):
        engine = load_engine(name)
        assert isinstance(engine, Engine) and isinstance(engine, PageAnalyser)
    assert isinstance(load_engine("docling"), Engine)
    assert isinstance(load_engine("gemini"), Engine)
    assert isinstance(load_engine("table"), Engine)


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


def test_ligatures_and_soft_hyphens_become_plain_text(tmp_path):
    class LigatureEngine(FakeRich):
        def extract(self, path, file_type, pages=None):
            return [ExtractedPage(1, "conﬁrmation ﬂight oﬀer re\u00adfund", "x", 0)]

    path = make_pdf(tmp_path / "a.pdf", digital_page)

    document = extract_document(
        path, "pdf", strategy="rich", fast=PyMuPDFEngine(), rich=LigatureEngine(), max_pages=5
    )

    assert "confirmation flight offer refund" in document.markdown


def test_complex_scripts_are_recognised():
    from ingestion.extraction.base import has_complex_script

    assert has_complex_script("नमस्ते, आपका ऑर्डर कल भेजा जाएगा।")  # Hindi
    assert has_complex_script("مرحبا بك في متجرنا")  # Arabic
    assert has_complex_script("Order 123: डिलीवरी कल")  # mixed, mostly Devanagari letters
    assert not has_complex_script("Refunds are paid within 14 days. ¿Qué tal? Grüße")
    assert not has_complex_script("Price list 2026 (नया)")  # a word or two is not enough
    assert not has_complex_script("")


def test_hybrid_sends_complex_script_pages_to_the_rich_engine_only_when_asked(tmp_path):
    from ingestion.extraction.base import ExtractedPage, PageInfo
    from ingestion.extraction.router import extract_document

    class Fast:
        name = "fast"

        def supports(self, file_type):
            return True

        def page_count(self, path):
            return 2

        def analyse(self, path):
            return [
                PageInfo(1, text_chars=500),
                PageInfo(2, text_chars=500, complex_script=True),
            ]

        def extract(self, path, file_type, pages=None):
            return [ExtractedPage(n, f"fast {n}", self.name, 0.1) for n in pages]

    class Rich(Fast):
        name = "rich"

        def extract(self, path, file_type, pages=None):
            return [ExtractedPage(n, f"rich {n}", self.name, 0.1) for n in pages]

    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")
    common = {"strategy": "hybrid", "fast": Fast(), "rich": Rich(), "max_pages": 500}

    default = extract_document(path, "pdf", **common)
    asked = extract_document(path, "pdf", complex_scripts_to_rich=True, **common)

    assert default.report()["pages_per_engine"] == {"fast": 2}
    assert asked.report()["pages_per_engine"] == {"fast": 1, "rich": 1}
    assert asked.pages[1].reasons == ["complex_script"]


# --------------------------------------------------------------------- rich_first
def _rich_first_engines(infos, rich_pages, layer_text="text layer words"):
    from ingestion.extraction.base import ExtractedPage

    class Fast:
        name = "fast"

        def supports(self, file_type):
            return True

        def page_count(self, path):
            return len(infos)

        def analyse(self, path):
            return infos

        def extract(self, path, file_type, pages=None):
            return [ExtractedPage(n, f"{layer_text} {n}", self.name, 0.1) for n in pages]

    class Rich(Fast):
        name = "gemini"

        def extract_tolerant(self, path, pages=None):
            return [rich_pages[n] for n in pages]

    return Fast(), Rich()


def _page(number, text, flags=()):
    from ingestion.extraction.base import ExtractedPage

    return ExtractedPage(number, text, "gemini", 0.5, input_tokens=10, flags=list(flags))


def _run_rich_first(tmp_path, fast, rich, fallback_ocr=None):
    from ingestion.extraction.router import extract_document

    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")
    return extract_document(
        path,
        "pdf",
        strategy="rich_first",
        fast=fast,
        rich=rich,
        max_pages=500,
        fallback_ocr=fallback_ocr,
    )


def test_rich_first_uses_the_rich_engine_for_every_page(tmp_path):
    from ingestion.extraction.base import PageInfo

    infos = [PageInfo(1, text_chars=500), PageInfo(2, text_chars=0)]
    fast, rich = _rich_first_engines(infos, {1: _page(1, "# Title"), 2: _page(2, "Scan text")})

    document = _run_rich_first(tmp_path, fast, rich)

    assert document.report()["pages_per_engine"] == {"gemini": 2}
    assert [p.markdown for p in document.pages] == ["# Title", "Scan text"]
    assert all(p.reasons == ["rich_first"] for p in document.pages)


def test_rich_first_falls_back_page_by_page(tmp_path):
    from ingestion.extraction.base import ExtractedPage, PageInfo

    infos = [
        PageInfo(1, text_chars=500),  # read fine
        PageInfo(2, text_chars=500),  # Gemini failed, text layer -> PyMuPDF
        PageInfo(3, text_chars=500),  # Gemini changed the text -> PyMuPDF
        PageInfo(4, text_chars=500, complex_script=True),  # Hindi: Gemini kept anyway
        PageInfo(5, text_chars=0),  # scan, Gemini failed -> backup OCR
    ]
    rich_pages = {
        1: _page(1, "Gemini 1"),
        2: _page(2, "", ["failed"]),
        3: _page(3, "Something else", ["text_layer_differs"]),
        4: _page(4, "हिंदी पाठ", ["text_layer_differs"]),
        5: _page(5, "", ["failed"]),
    }
    fast, rich = _rich_first_engines(infos, rich_pages)

    class Ocr:
        name = "docling"

        def extract(self, path, file_type, pages=None):
            assert pages == [5]
            return [ExtractedPage(5, "OCR text", self.name, 9.0)]

    document = _run_rich_first(tmp_path, fast, rich, fallback_ocr=Ocr())
    pages = {p.number: p for p in document.pages}

    assert (pages[1].engine, pages[1].markdown) == ("gemini", "Gemini 1")
    assert (pages[2].engine, pages[2].flags) == ("fast", ["failed", "rich_failed"])
    assert pages[3].engine == "fast"
    assert pages[3].flags == ["text_layer_differs", "kept_text_layer", "needs_review"]
    assert pages[3].input_tokens == 10  # Gemini was still paid for
    assert (pages[4].engine, pages[4].markdown) == ("gemini", "हिंदी पाठ")
    assert (pages[5].engine, pages[5].markdown) == ("docling", "OCR text")
    assert pages[5].flags == ["rich_failed", "fallback_ocr"]


def test_rich_first_without_backup_ocr_keeps_failed_scans_empty(tmp_path):
    from ingestion.extraction.base import PageInfo

    infos = [PageInfo(1, text_chars=500), PageInfo(2, text_chars=0)]
    rich_pages = {1: _page(1, "Gemini 1"), 2: _page(2, "", ["failed"])}
    fast, rich = _rich_first_engines(infos, rich_pages)

    document = _run_rich_first(tmp_path, fast, rich)

    assert document.pages[1].markdown == ""
    assert document.pages[1].flags == ["rich_failed"]


def test_rich_first_says_not_available_when_nothing_could_be_read(tmp_path):
    import pytest

    from ingestion.extraction.base import ExtractionError, PageInfo

    infos = [PageInfo(1, text_chars=0)]
    fast, rich = _rich_first_engines(infos, {1: _page(1, "", ["failed"])})

    with pytest.raises(ExtractionError, match="not available"):
        _run_rich_first(tmp_path, fast, rich)


def test_rich_first_lets_the_rich_engine_check_the_text_layer_when_they_disagree(tmp_path):
    from ingestion.extraction.base import PageInfo

    infos = [PageInfo(1, text_chars=500), PageInfo(2, text_chars=500)]
    rich_pages = {
        1: _page(1, "Changed text", ["text_layer_differs"]),
        2: _page(2, "Changed again", ["text_layer_differs"]),
    }
    fast, rich = _rich_first_engines(infos, rich_pages)
    seen = []

    def check(path, number, text):
        seen.append((number, text))
        if number == 1:  # the corrected text now agrees with the text layer
            return _page(1, "Corrected text layer words 1", ["checked"])
        return _page(2, "Still different", ["text_layer_differs", "checked"])

    rich.check = check

    document = _run_rich_first(tmp_path, fast, rich)
    first, second = document.pages

    assert seen == [(1, "text layer words 1"), (2, "text layer words 2")]
    assert (first.engine, first.markdown) == ("gemini", "Corrected text layer words 1")
    assert first.flags == ["text_layer_differs", "checked"]
    assert first.input_tokens == 20  # the first reading and the check
    assert (second.engine, second.markdown) == ("fast", "text layer words 2")
    assert second.flags == ["text_layer_differs", "kept_text_layer", "needs_review"]


def _scan_with_hidden_text(document) -> None:
    """A scanned page (page-sized picture) with an invisible OCR text layer on top."""
    from tests.documents import PARAGRAPH, scanned_page

    scanned_page(document)
    page = document[-1]
    page.insert_textbox(page.rect + (40, 40, -40, -40), PARAGRAPH, render_mode=3)


def test_a_scan_with_a_hidden_text_layer_goes_to_the_rich_engine(tmp_path):
    from ingestion.extraction.engines import load_engine
    from ingestion.extraction.pymupdf_engine import PyMuPDFEngine
    from tests.documents import digital_page, make_pdf

    path = make_pdf(tmp_path / "a.pdf", digital_page, _scan_with_hidden_text)

    for analyser in (PyMuPDFEngine(), load_engine("pypdfium2")):
        digital, scan = analyser.analyse(path)
        assert digital.reasons == []
        assert scan.text_chars >= 50  # the hidden layer has plenty of text...
        assert scan.reasons == ["scanned_text_layer"]  # ...but it is a scan


# ------------------------------------------------- fast first, two passes (0015)
def test_first_pass_reads_text_layers_now_and_leaves_difficult_pages(mixed_pdf):
    from ingestion.extraction.router import first_pass

    result = first_pass(mixed_pdf, "pdf", strategy="hybrid", fast=PyMuPDFEngine(), max_pages=500)

    assert result.rich_pages == [2, 3, 4]  # table, columns, scan
    texts = {page.number: page.markdown for page in result.document.pages}
    assert texts[1].startswith("Refund policy")
    assert texts[3].strip()  # two columns: searchable now, improved by the rich pass later
    assert texts[2] == ""  # the small table has less than MIN_TEXT_CHARS of text
    assert texts[4] == ""  # the scan has no text until the rich engine reads it
    assert result.document.markdown.count("<!-- page") == 4


def test_first_pass_with_the_fast_strategy_leaves_nothing(mixed_pdf):
    from ingestion.extraction.router import first_pass

    result = first_pass(mixed_pdf, "pdf", strategy="fast", fast=PyMuPDFEngine(), max_pages=500)

    assert result.rich_pages == []


def test_first_pass_of_a_scan_only_pdf_is_not_a_failure(tmp_path):
    from ingestion.extraction.router import first_pass

    path = make_pdf(tmp_path / "scan.pdf", scanned_page, scanned_page)

    result = first_pass(path, "pdf", strategy="hybrid", fast=PyMuPDFEngine(), max_pages=500)

    assert result.rich_pages == [1, 2]
    assert all(page.markdown == "" for page in result.document.pages)
    with pytest.raises(ExtractionError, match="No text"):  # nothing will come later
        first_pass(path, "pdf", strategy="fast", fast=PyMuPDFEngine(), max_pages=500)


def test_first_pass_rich_first_keeps_complex_script_text_layers_for_the_rich_engine(tmp_path):
    from ingestion.extraction.base import PageInfo
    from ingestion.extraction.router import first_pass

    infos = [
        PageInfo(1, text_chars=500),
        PageInfo(2, text_chars=500, complex_script=True),  # Hindi: text layer often wrong
        PageInfo(3, text_chars=0),  # scan
    ]
    fast, _ = _rich_first_engines(infos, {})
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")

    result = first_pass(path, "pdf", strategy="rich_first", fast=fast, max_pages=500)

    assert result.rich_pages == [1, 2, 3]
    assert [p.markdown for p in result.document.pages] == ["text layer words 1", "", ""]


def test_first_pass_reads_docx_completely(tmp_path):
    from ingestion.extraction.router import first_pass

    docx = FakeRich()
    result = first_pass(
        tmp_path / "a.docx", "docx", strategy="rich_first", fast=PyMuPDFEngine(),
        max_pages=500, docx=docx,
    )  # fmt: skip

    assert result.rich_pages == []
    assert docx.asked == [None]


def test_first_pass_checks_the_page_limit(tmp_path):
    from ingestion.extraction.router import first_pass

    path = make_pdf(tmp_path / "a.pdf", digital_page, digital_page)
    with pytest.raises(ExtractionError, match="more than 1 pages"):
        first_pass(path, "pdf", strategy="hybrid", fast=PyMuPDFEngine(), max_pages=1)


def test_rich_batch_reads_only_the_asked_pages(mixed_pdf):
    from ingestion.extraction.router import rich_batch

    rich = FakeRich()
    rich.extract_tolerant = lambda path, pages: rich.extract(path, "pdf", pages)

    pages = rich_batch(mixed_pdf, [4, 2, 99], strategy="hybrid", fast=PyMuPDFEngine(), rich=rich)

    assert rich.asked == [[2, 4]]  # sorted; page 99 does not exist
    assert [(p.number, p.markdown) for p in pages] == [
        (2, "rich text of page 2"),
        (4, "rich text of page 4"),
    ]
    assert "tables" in pages[0].reasons and pages[1].reasons == ["little_text"]


def test_rich_batch_returns_unread_pages_empty_and_uses_the_backup_ocr_for_scans(tmp_path):
    from ingestion.extraction.base import PageInfo
    from ingestion.extraction.router import rich_batch

    infos = [PageInfo(1, text_chars=500), PageInfo(2, text_chars=0), PageInfo(3, text_chars=0)]
    rich_pages = {
        1: _page(1, "", ["failed"]),  # keeps its pass-1 text (the caller does that)
        2: _page(2, "", ["stopped_recitation"]),  # scan -> backup OCR
        3: _page(3, "Scan read by Gemini"),
    }
    fast, rich = _rich_first_engines(infos, rich_pages)

    class Ocr:
        name = "docling"

        def extract(self, path, file_type, pages=None):
            assert pages == [2]
            return [ExtractedPage(2, "OCR text", self.name, 9.0)]

    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")
    pages = rich_batch(path, [1, 2, 3], strategy="hybrid", fast=fast, rich=rich, fallback_ocr=Ocr())

    assert [(p.number, p.markdown, p.flags) for p in pages] == [
        (1, "", ["failed", "rich_failed"]),
        (2, "OCR text", ["stopped_recitation", "rich_failed", "fallback_ocr"]),
        (3, "Scan read by Gemini", []),
    ]
    assert pages[0].input_tokens == 10  # tokens of the failed call are still counted


def test_rich_batch_settles_disagreements_only_with_rich_first(tmp_path):
    from ingestion.extraction.base import PageInfo
    from ingestion.extraction.router import rich_batch

    infos = [PageInfo(1, text_chars=500)]
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")

    for strategy, engine in (("rich_first", "fast"), ("hybrid", "gemini")):
        fast, rich = _rich_first_engines(
            infos, {1: _page(1, "Something else", ["text_layer_differs"])}
        )
        (page,) = rich_batch(path, [1], strategy=strategy, fast=fast, rich=rich)
        assert page.engine == engine  # rich_first: no check() -> keeps the text layer
