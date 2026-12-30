"""Shared types of the extraction engines (B15 - Kiran). No Django: runs in its own process."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# Tables and pictures as knowledge (decision 0041)
CSV = "text/csv"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PNG = "image/png"
JPEG = "image/jpeg"
WEBP = "image/webp"
FILE_TYPES = {
    PDF: "pdf",
    DOCX: "docx",
    CSV: "csv",
    XLSX: "xlsx",
    PNG: "png",
    JPEG: "jpeg",
    WEBP: "webp",
}
TABLE_TYPES = {"csv", "xlsx"}
IMAGE_TYPES = {"png": PNG, "jpeg": JPEG, "webp": WEBP}  # file type -> MIME type


class ExtractionError(Exception):
    """Extraction failed. The message is shown to the client as status_detail: keep it plain."""


@dataclass
class PageInfo:
    """What the fast engine found out about one PDF page (used to choose the engine)."""

    number: int  # from 1
    text_chars: int
    has_tables: bool = False
    multi_column: bool = False
    image_coverage: float = 0.0  # share of the page covered by images, 0..1
    # Mostly Indic, Arabic, Hebrew, Thai... text: text layers of these scripts are often read
    # wrongly (letters out of order, broken conjuncts). Routed only if the router is asked to.
    complex_script: bool = False

    @property
    def reasons(self) -> list[str]:
        """Why this page needs the rich engine (empty = the fast engine is enough)."""
        found = []
        if self.text_chars < MIN_TEXT_CHARS:
            found.append("little_text")  # probably scanned: needs OCR
        elif self.image_coverage >= SCAN_IMAGE_COVERAGE:
            # Text on top of a page-sized picture: a scan with a hidden OCR text layer made by
            # the scanner. That layer is often wrong (B15: real-scan-01/02), so read the image.
            found.append("scanned_text_layer")
        if self.has_tables:
            found.append("tables")
        if self.multi_column:
            found.append("columns")
        return found


MIN_TEXT_CHARS = 50
SCAN_IMAGE_COVERAGE = 0.8  # share of the page covered by images that makes it a scan

# Unicode blocks of scripts whose PDF text layers are often wrong: Hebrew, Arabic (with its
# supplements and presentation forms), the Indic scripts (Devanagari to Sinhala), Thai, Lao,
# Tibetan, Myanmar, Khmer.
COMPLEX_SCRIPT_RANGES = [
    (0x0590, 0x08FF),
    (0x0900, 0x0DFF),
    (0x0E00, 0x0FFF),
    (0x1000, 0x109F),
    (0x1780, 0x17FF),
    (0xFB1D, 0xFDFF),
    (0xFE70, 0xFEFF),
]
COMPLEX_SCRIPT_SHARE = 0.2  # of the page's letters


def has_complex_script(text: str) -> bool:
    """True when at least a fifth of the letters are in a complex script."""
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return False
    complex_letters = sum(
        1 for ch in letters if any(lo <= ord(ch) <= hi for lo, hi in COMPLEX_SCRIPT_RANGES)
    )
    return complex_letters / len(letters) >= COMPLEX_SCRIPT_SHARE


@dataclass
class ExtractedPage:
    number: int | None  # None for formats without pages (DOCX, tables, pictures)
    markdown: str
    engine: str
    seconds: float
    reasons: list[str] = field(default_factory=list)  # why the rich engine was used
    # Paid AI engines (Gemini): tokens used for this page, and doubts about the result
    input_tokens: int = 0
    output_tokens: int = 0
    flags: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        data = asdict(self)
        data["chars"] = len(data.pop("markdown"))
        return data


@runtime_checkable
class Engine(Protocol):
    """An extraction engine. `options` come from settings (see engines.engine_options)."""

    name: str

    def supports(self, file_type: str) -> bool: ...

    def extract(
        self, path: Path, file_type: str, pages: list[int] | None = None
    ) -> list[ExtractedPage]:
        """Markdown per page; `pages` = only these PDF page numbers (None = all)."""
        ...


@runtime_checkable
class PageAnalyser(Protocol):
    """A fast engine that can also look at PDF pages, so the router can choose per page."""

    def page_count(self, path: Path) -> int: ...

    def analyse(self, path: Path) -> list[PageInfo]: ...
