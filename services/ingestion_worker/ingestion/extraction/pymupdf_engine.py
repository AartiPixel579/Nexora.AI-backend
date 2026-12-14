"""PyMuPDF engine: fast text from digital PDF pages, and the page analysis (B15 - Kiran).

Licence: PyMuPDF is AGPL-3.0 or commercial (Artifex). The free version is used for development
and testing; a commercial licence is needed before production (decision 0007).
PyMuPDF cannot open DOCX (only its paid "Pro" edition can), so DOCX goes to the rich engine.
"""

from __future__ import annotations

import time
from pathlib import Path

import pymupdf

from ingestion.extraction.base import (
    ExtractedPage,
    ExtractionError,
    PageInfo,
    has_complex_script,
)

COLUMN_MIN_BLOCKS = 2  # text blocks needed on each side to count as two columns


class PyMuPDFEngine:
    name = "pymupdf"

    def __init__(self, options: dict | None = None):
        self.options = options or {}

    def supports(self, file_type: str) -> bool:
        return file_type == "pdf"

    # ----------------------------------------------------------------- reading
    def page_count(self, path: Path) -> int:
        with _open(path) as document:
            return document.page_count

    def extract(
        self, path: Path, file_type: str, pages: list[int] | None = None
    ) -> list[ExtractedPage]:
        if file_type != "pdf":
            raise ExtractionError("This file type needs the rich extraction engine.")
        results = []
        with _open(path) as document:
            for number in pages or range(1, document.page_count + 1):
                started = time.perf_counter()
                markdown = page_markdown(document[number - 1])
                results.append(
                    ExtractedPage(number, markdown, self.name, time.perf_counter() - started)
                )
        return results

    # ----------------------------------------------------------------- analysis
    def analyse(self, path: Path) -> list[PageInfo]:
        with _open(path) as document:
            return [analyse_page(page, page.number + 1) for page in document]


def page_markdown(page) -> str:
    """The page's text blocks in reading order, one paragraph per block."""
    blocks = page.get_text("blocks", sort=True)
    paragraphs = []
    for block in blocks:
        if block[6] != 0:  # 0 = text block, 1 = image block
            continue
        text = " ".join(block[4].split())
        if text:
            paragraphs.append(text)
    return "\n\n".join(paragraphs)


def analyse_page(page, number: int) -> PageInfo:
    text = page.get_text("text")
    return PageInfo(
        number=number,
        text_chars=len("".join(text.split())),
        has_tables=_has_tables(page),
        multi_column=_is_multi_column(page),
        image_coverage=_image_coverage(page),
        complex_script=has_complex_script(text),
    )


def _has_tables(page) -> bool:
    try:
        return bool(page.find_tables().tables)
    except Exception:  # table detection is a heuristic; never fail the extraction for it
        return False


def _is_multi_column(page) -> bool:
    """Text blocks that sit side by side: some only in the left half, some only in the right."""
    width = page.rect.width
    left = right = 0
    for block in page.get_text("blocks"):
        x0, _, x1, _, text, _, block_type = block[:7]
        if block_type != 0 or len(text.strip()) < 40:
            continue
        if x1 < width * 0.55:
            left += 1
        elif x0 > width * 0.45:
            right += 1
    return left >= COLUMN_MIN_BLOCKS and right >= COLUMN_MIN_BLOCKS


def _image_coverage(page) -> float:
    area = page.rect.width * page.rect.height or 1
    covered = 0.0
    for info in page.get_image_info():
        x0, y0, x1, y1 = info["bbox"]
        covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return min(1.0, covered / area)


class _open:
    """Open a PDF, with plain errors for broken and password-protected files."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        try:
            self.document = pymupdf.open(self.path, filetype="pdf")
        except Exception as exc:
            raise ExtractionError("The file is not a readable PDF.") from exc
        if self.document.needs_pass:
            self.document.close()
            raise ExtractionError("The PDF is password-protected.")
        return self.document

    def __exit__(self, *exc):
        self.document.close()
