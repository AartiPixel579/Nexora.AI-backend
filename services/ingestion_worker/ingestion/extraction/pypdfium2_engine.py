"""pypdfium2 engine: fast text from digital PDF pages (B15 - Kiran).

Licence: Apache-2.0 / BSD-3 (PDFium itself is BSD-style): free for commercial use. Tested
next to PyMuPDF in the evaluation, because PyMuPDF needs a paid licence for production.

Limits compared with PyMuPDF: PDFium has no table detection, so with this engine the hybrid
strategy sends pages to the rich engine only for columns or little text (scans).
"""

from __future__ import annotations

import time
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from ingestion.extraction.base import (
    ExtractedPage,
    ExtractionError,
    PageInfo,
    has_complex_script,
)

COLUMN_MIN_LINES = 4  # text lines needed on each side to count as two columns
PARAGRAPH_GAP = 1.6  # a gap bigger than this many line heights starts a new paragraph


class Pypdfium2Engine:
    name = "pypdfium2"

    def __init__(self, options: dict | None = None):
        self.options = options or {}

    def supports(self, file_type: str) -> bool:
        return file_type == "pdf"

    def page_count(self, path: Path) -> int:
        document = _open(path)
        try:
            return len(document)
        finally:
            document.close()

    def extract(
        self, path: Path, file_type: str, pages: list[int] | None = None
    ) -> list[ExtractedPage]:
        if file_type != "pdf":
            raise ExtractionError("This file type needs the rich extraction engine.")
        document = _open(path)
        try:
            results = []
            for number in pages or range(1, len(document) + 1):
                started = time.perf_counter()
                markdown = page_markdown(document[number - 1])
                results.append(
                    ExtractedPage(number, markdown, self.name, time.perf_counter() - started)
                )
            return results
        finally:
            document.close()

    def analyse(self, path: Path) -> list[PageInfo]:
        document = _open(path)
        try:
            return [_analyse(document[index], index + 1) for index in range(len(document))]
        finally:
            document.close()


def _lines(page) -> list[tuple[float, float, float, float, str]]:
    """Text lines as (left, bottom, right, top, text), top of the page first."""
    textpage = page.get_textpage()
    lines = []
    for index in range(textpage.count_rects()):
        left, bottom, right, top = textpage.get_rect(index)
        text = " ".join(textpage.get_text_bounded(left, bottom, right, top).split())
        if text:
            lines.append((left, bottom, right, top, text))
    lines.sort(key=lambda line: (-line[3], line[0]))  # PDF y grows upwards
    return lines


def page_markdown(page) -> str:
    """Lines joined into paragraphs; a big vertical gap starts a new paragraph."""
    paragraphs: list[list[str]] = []
    previous = None
    for left, bottom, right, top, text in _lines(page):
        height = max(1.0, top - bottom)
        if previous is None or (previous[1] - top) > PARAGRAPH_GAP * height:
            paragraphs.append([])
        paragraphs[-1].append(text)
        previous = (left, bottom, right, top)
    return "\n\n".join(" ".join(lines) for lines in paragraphs)


def _analyse(page, number: int) -> PageInfo:
    width, height = page.get_size()
    lines = _lines(page)
    text_chars = sum(len(line[4].replace(" ", "")) for line in lines)
    left = sum(1 for line in lines if line[2] < width * 0.55 and len(line[4]) > 20)
    right = sum(1 for line in lines if line[0] > width * 0.45 and len(line[4]) > 20)
    covered = 0.0
    for image in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
        x0, y0, x1, y1 = image.get_bounds()
        covered += max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return PageInfo(
        number=number,
        text_chars=text_chars,
        has_tables=False,  # PDFium cannot detect tables
        multi_column=left >= COLUMN_MIN_LINES and right >= COLUMN_MIN_LINES,
        image_coverage=min(1.0, covered / ((width * height) or 1)),
        complex_script=has_complex_script(" ".join(line[4] for line in lines)),
    )


def _open(path: Path):
    try:
        return pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as exc:
        if "password" in str(exc).lower():
            raise ExtractionError("The PDF is password-protected.") from exc
        raise ExtractionError("The file is not a readable PDF.") from exc
