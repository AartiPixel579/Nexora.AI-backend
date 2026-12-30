"""Choose the engine per page and put the document together (B15 - Kiran).

Strategies (EXTRACTION_STRATEGY):
- hybrid: PDF pages with enough text, no tables and one column -> fast engine;
          pages with tables, columns or little text (scanned) -> rich engine
- fast:   fast engine only (where it supports the file type)
- rich:   rich engine only
- rich_first (with EXTRACTION_RICH_ENGINE=gemini: "Gemini first"): the rich engine reads every
          PDF page; per page, a backup is used only where needed:
            rich engine read it                      -> rich engine's text
            its text misses most words of the page's
            text layer (changed/left out text?)      -> the rich engine checks the fast
                                                        engine's text against the page (Gemini:
                                                        check()); agrees now -> that (checked),
                                                        else the fast engine's text
                                                        (kept_text_layer, needs_review)
                                                        - not for complex scripts, whose text
                                                        layers are the wrong ones
            rich engine failed, page has text layer  -> fast engine's text (rich_failed: the
                                                        worker re-reads these later, B15 part 3)
            rich engine failed, scanned page         -> fallback OCR engine (Docling) if set
                                                        (EXTRACTION_FALLBACK_OCR), else empty
          If no page has text and the rich engine failed: "service not available" (the task
          retries later), not "no text".
DOCX files go to the DOCX engine (EXTRACTION_DOCX_ENGINE) whatever the strategy, because the
rich engine may read PDF only (Gemini).
complex_scripts_to_rich (EXTRACTION_COMPLEX_SCRIPTS_TO_RICH): hybrid also sends pages mostly in
Indic, Arabic, Hebrew, Thai... scripts to the rich engine, whose text layers are often read
wrongly. Worth it with Gemini (reads the page image); not with Docling (it was worse on Hindi).
The evaluation (B15 report) compares the three and decides which one we keep.

Fast first, improve in the background (decision 0015; B15 part 3). The worker does not use
extract_document() any more but the two passes (the evaluation tools still use it):
- first_pass(): the fast engine reads every page with a usable text layer, so those pages are
  searchable at once; it also says which pages the rich engine must still read (hybrid: the
  difficult ones; rich and rich_first: all). Scans and complex-script pages that go to the
  rich engine stay empty in pass 1 (their text layers are missing or often wrong).
- rich_batch(): the rich engine reads a few of those pages (an ingestion.rich_pages batch).
  A page it cannot read comes back empty and flagged rich_failed: it keeps its pass-1 text,
  or gets the backup OCR's text (scans, if EXTRACTION_FALLBACK_OCR is set). With rich_first,
  disagreements with the text layer are settled as in extract_document().
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ingestion.extraction.base import (
    MIN_TEXT_CHARS,
    Engine,
    ExtractedPage,
    ExtractionError,
    PageAnalyser,
)

STRATEGIES = {"hybrid", "fast", "rich", "rich_first"}
NOT_AVAILABLE = "The document reading service is not available."

# Typographic ligatures (one character for "fi", "fl", ...) and invisible soft hyphens break
# search: "conﬁrmation" must be found as "confirmation". Found in the B15 evaluation.
TEXT_FIXES = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "st",
        "\ufb06": "st",
        "\u00ad": "",
    }
)


def clean_text(text: str) -> str:
    return text.translate(TEXT_FIXES)


@dataclass
class Document:
    markdown: str
    pages: list[ExtractedPage]

    def report(self) -> dict:
        engines: dict[str, int] = {}
        for page in self.pages:
            engines[page.engine] = engines.get(page.engine, 0) + 1
        return {
            "page_count": len(self.pages),
            "pages_per_engine": engines,
            "seconds": round(sum(p.seconds for p in self.pages), 3),
            "chars": len(self.markdown),
            "input_tokens": sum(p.input_tokens for p in self.pages),
            "output_tokens": sum(p.output_tokens for p in self.pages),
            "flagged_pages": sum(1 for p in self.pages if p.flags),
            "pages": [p.summary() for p in self.pages],
        }


def extract_document(
    path: Path,
    file_type: str,
    *,
    strategy: str,
    fast: Engine,
    rich: Engine,
    max_pages: int,
    docx: Engine | None = None,
    complex_scripts_to_rich: bool = False,
    fallback_ocr: Engine | None = None,
) -> Document:
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown extraction strategy {strategy!r}")

    if file_type == "pdf" and isinstance(fast, PageAnalyser):
        _check_page_count(path, fast, max_pages)

    if file_type != "pdf" and docx is not None:  # DOCX, tables, pictures: the whole file
        pages = docx.extract(path, file_type)
    elif strategy == "fast" and fast.supports(file_type):
        pages = fast.extract(path, file_type)
    elif strategy == "hybrid" and file_type == "pdf" and isinstance(fast, PageAnalyser):
        pages = _hybrid(path, fast, rich, complex_scripts_to_rich)
    elif strategy == "rich_first" and file_type == "pdf" and isinstance(fast, PageAnalyser):
        pages = _rich_first(path, fast, rich, fallback_ocr)
    else:
        pages = rich.extract(path, file_type)

    return _document(pages)


def _check_page_count(path: Path, fast: PageAnalyser, max_pages: int) -> None:
    count = fast.page_count(path)
    if count > max_pages:
        raise ExtractionError(f"The document has more than {max_pages} pages.")
    if count == 0:
        raise ExtractionError("The document has no pages.")


def _document(pages: list[ExtractedPage], *, text_may_come_later: bool = False) -> Document:
    pages.sort(key=lambda page: page.number or 0)
    for page in pages:
        page.markdown = clean_text(page.markdown)
    if not text_may_come_later and not any(page.markdown.strip() for page in pages):
        raise ExtractionError("No text could be found in the document.")
    return Document(join_pages(pages), pages)


# ------------------------------------------------------------- fast first (0015)
@dataclass
class FirstPass:
    document: Document  # every page; pages left for the rich engine may be empty
    rich_pages: list[int]  # pages an ingestion.rich_pages batch must still read


def first_pass(
    path: Path,
    file_type: str,
    *,
    strategy: str,
    fast: Engine,
    max_pages: int,
    docx: Engine | None = None,
    complex_scripts_to_rich: bool = False,
) -> FirstPass:
    """Pass 1 of decision 0015: what the fast engine can read now, and what is left."""
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown extraction strategy {strategy!r}")
    if file_type != "pdf" and docx is not None:  # DOCX, tables, pictures: the whole file
        return FirstPass(_document(docx.extract(path, file_type)), [])
    if not (file_type == "pdf" and isinstance(fast, PageAnalyser)):
        if not fast.supports(file_type):
            raise ExtractionError("This file type is not supported.")
        return FirstPass(_document(fast.extract(path, file_type)), [])

    _check_page_count(path, fast, max_pages)
    infos = fast.analyse(path)
    if strategy == "fast":
        later: set[int] = set()
    elif strategy == "hybrid":
        later = {
            info.number
            for info in infos
            if info.reasons or (complex_scripts_to_rich and info.complex_script)
        }
    else:  # rich, rich_first: the rich engine reads every page
        later = {info.number for info in infos}

    # Searchable now: every page with a usable text layer, except complex-script pages that
    # the rich engine will read anyway (their text layers are often wrong)
    now = [
        info.number
        for info in infos
        if info.text_chars >= MIN_TEXT_CHARS and not (info.number in later and info.complex_script)
    ]
    read = {page.number: page for page in fast.extract(path, "pdf", now)} if now else {}
    pages = [
        read.get(info.number) or ExtractedPage(info.number, "", fast.name, 0.0) for info in infos
    ]
    return FirstPass(_document(pages, text_may_come_later=bool(later)), sorted(later))


def rich_batch(
    path: Path,
    numbers: list[int],
    *,
    strategy: str,
    fast: PageAnalyser,
    rich: Engine,
    fallback_ocr: Engine | None = None,
) -> list[ExtractedPage]:
    """Pass 2 of decision 0015 for a few pages. Every asked page comes back: with the rich
    engine's text, or empty and flagged rich_failed (the caller keeps the pass-1 text)."""
    infos = {info.number: info for info in fast.analyse(path)}
    wanted = sorted(n for n in set(numbers) if n in infos)
    read = {page.number: page for page in _read_tolerant(rich, path, wanted)} if wanted else {}
    settle = strategy == "rich_first"
    with_layer = [n for n in wanted if infos[n].text_chars >= MIN_TEXT_CHARS]
    layer = (
        {page.number: page for page in fast.extract(path, "pdf", with_layer)}
        if settle and with_layer
        else {}
    )

    pages: list[ExtractedPage] = []
    scans_failed: list[int] = []
    for number in wanted:
        info, page = infos[number], read.get(number)
        reasons = ["rich_first"] if settle else info.reasons or ["complex_script"]
        if page is None or _unusable(page) or not page.markdown.strip():
            flags = list(page.flags) if page else ["missing"]
            if page is not None and not _unusable(page):
                flags.append("empty")  # an engine that returns no text without saying so
            flags.append("rich_failed")
            empty = ExtractedPage(number, "", rich.name, 0.0, reasons, flags=flags)
            if page is not None:
                empty.seconds = page.seconds
                empty.input_tokens, empty.output_tokens = page.input_tokens, page.output_tokens
            pages.append(empty)
            if info.text_chars < MIN_TEXT_CHARS:
                scans_failed.append(number)
        elif (
            settle
            and "text_layer_differs" in page.flags
            and not info.complex_script
            and number in layer
        ):
            pages.append(_settle_disagreement(path, rich, page, layer[number]))
        else:
            page.reasons = reasons
            pages.append(page)

    if scans_failed and fallback_ocr is not None:
        try:
            ocr = {p.number: p for p in fallback_ocr.extract(path, "pdf", scans_failed)}
        except ExtractionError:
            ocr = {}
        for index, page in enumerate(pages):
            if page.number in ocr:
                replacement = ocr[page.number]
                replacement.flags = [*page.flags, "fallback_ocr"]
                replacement.reasons = page.reasons
                pages[index] = replacement

    for page in pages:
        page.markdown = clean_text(page.markdown)
    return pages


def _hybrid(
    path: Path, fast: PageAnalyser, rich: Engine, complex_scripts_to_rich: bool = False
) -> list[ExtractedPage]:
    infos = fast.analyse(path)
    rich_pages = {}
    for info in infos:
        reasons = info.reasons
        if complex_scripts_to_rich and info.complex_script:
            reasons = [*reasons, "complex_script"]
        if reasons:
            rich_pages[info.number] = reasons
    fast_numbers = [info.number for info in infos if info.number not in rich_pages]

    pages = fast.extract(path, "pdf", fast_numbers) if fast_numbers else []
    if not rich_pages:
        return pages
    texts = {info.number: info.text_chars for info in infos}
    read = rich.extract(path, "pdf", sorted(rich_pages))
    # Pages the rich engine returned without usable text (e.g. Gemini's filter stopped it):
    # use the fast engine's text where the page has a text layer, flagged rich_failed
    unusable = [
        page.number
        for page in read
        if _unusable(page) and texts.get(page.number, 0) >= MIN_TEXT_CHARS
    ]
    backups = {p.number: p for p in fast.extract(path, "pdf", unusable)} if unusable else {}
    for page in read:
        if page.number in backups:
            backup = backups[page.number]
            backup.flags = [*page.flags, "rich_failed"]
            backup.input_tokens, backup.output_tokens = page.input_tokens, page.output_tokens
            page = backup
        page.reasons = rich_pages.get(page.number, [])
        pages.append(page)
    return pages


def _unusable(page: ExtractedPage) -> bool:
    """The rich engine gave no usable text for this page."""
    return any(
        flag in {"failed", "missing", "empty"} or flag.startswith("stopped_") for flag in page.flags
    )


def _rich_first(
    path: Path, fast: PageAnalyser, rich: Engine, fallback_ocr: Engine | None
) -> list[ExtractedPage]:
    infos = {info.number: info for info in fast.analyse(path)}
    numbers = sorted(infos)
    layer = {page.number: page for page in fast.extract(path, "pdf", numbers)}  # backup + check
    read = {page.number: page for page in _read_tolerant(rich, path, numbers)}

    pages: list[ExtractedPage] = []
    scans_failed: list[int] = []
    for number in numbers:
        info, page, backup = infos[number], read.get(number), layer[number]
        failed = page is None or _unusable(page)
        has_layer = info.text_chars >= MIN_TEXT_CHARS
        if not failed and "text_layer_differs" in page.flags and not info.complex_script:
            pages.append(_settle_disagreement(path, rich, page, backup))
        elif not failed:
            page.reasons = ["rich_first"]
            pages.append(page)
        elif has_layer:
            backup.flags = [*(page.flags if page else []), "rich_failed"]
            backup.reasons = ["rich_first"]
            pages.append(backup)
        else:
            scans_failed.append(number)
            pages.append(
                ExtractedPage(number, "", rich.name, 0.0, ["rich_first"], flags=["rich_failed"])
            )

    if scans_failed and fallback_ocr is not None:
        try:
            ocr = {p.number: p for p in fallback_ocr.extract(path, "pdf", scans_failed)}
        except ExtractionError:
            ocr = {}
        for index, page in enumerate(pages):
            if page.number in ocr:
                replacement = ocr[page.number]
                replacement.flags = [*replacement.flags, "rich_failed", "fallback_ocr"]
                replacement.reasons = ["rich_first"]
                pages[index] = replacement

    rich_failed = any("rich_failed" in page.flags for page in pages)
    if rich_failed and not any(page.markdown.strip() for page in pages):
        raise ExtractionError(NOT_AVAILABLE)  # not "no text": try again later
    return pages


def _settle_disagreement(
    path: Path, rich: Engine, page: ExtractedPage, backup: ExtractedPage
) -> ExtractedPage:
    """The rich engine's text and the text layer disagree: let the rich engine check the text
    layer's version against the page. If its corrected text agrees with the text layer, use it;
    otherwise keep the text layer's words and flag the page for a person to look at."""
    tokens_in, tokens_out = page.input_tokens, page.output_tokens
    if hasattr(rich, "check"):
        checked = rich.check(path, page.number, backup.markdown)
        tokens_in += checked.input_tokens
        tokens_out += checked.output_tokens
        if not {"failed", "missing", "empty", "text_layer_differs"} & set(checked.flags):
            checked.flags = ["text_layer_differs", *checked.flags]
            checked.reasons = ["rich_first"]
            checked.input_tokens, checked.output_tokens = tokens_in, tokens_out
            return checked
    backup.flags = [*page.flags, "kept_text_layer", "needs_review"]
    backup.reasons = ["rich_first"]
    backup.input_tokens, backup.output_tokens = tokens_in, tokens_out
    return backup


def _read_tolerant(rich: Engine, path: Path, numbers: list[int]) -> list[ExtractedPage]:
    """Every page from the rich engine; pages it could not read come back flagged `failed`."""
    if hasattr(rich, "extract_tolerant"):
        return rich.extract_tolerant(path, numbers)
    try:
        return rich.extract(path, "pdf", numbers)
    except ExtractionError:
        return [ExtractedPage(n, "", rich.name, 0.0, flags=["failed"]) for n in numbers]


def join_pages(pages: list[ExtractedPage]) -> str:
    """One Markdown document; a comment marks where each PDF page starts (for citations)."""
    parts = []
    for page in pages:
        text = page.markdown.strip()
        if page.number is not None:
            marker = f"<!-- page {page.number} -->"
            parts.append(f"{marker}\n\n{text}" if text else marker)
        elif text:
            parts.append(text)
    return "\n\n".join(parts).strip() + "\n"
