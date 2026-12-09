"""Shared types of the extraction engines (B15 - Kiran). No Django: runs in its own process."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FILE_TYPES = {PDF: "pdf", DOCX: "docx"}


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

    @property
    def reasons(self) -> list[str]:
        """Why this page needs the rich engine (empty = the fast engine is enough)."""
        found = []
        if self.text_chars < MIN_TEXT_CHARS:
            found.append("little_text")  # probably scanned: needs OCR
        if self.has_tables:
            found.append("tables")
        if self.multi_column:
            found.append("columns")
        return found


MIN_TEXT_CHARS = 50


@dataclass
class ExtractedPage:
    number: int | None  # None for formats without pages (DOCX)
    markdown: str
    engine: str
    seconds: float
    reasons: list[str] = field(default_factory=list)  # why the rich engine was used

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
