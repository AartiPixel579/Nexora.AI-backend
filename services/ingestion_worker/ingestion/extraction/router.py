"""Choose the engine per page and put the document together (B15 - Kiran).

Strategies (EXTRACTION_STRATEGY):
- hybrid: PDF pages with enough text, no tables and one column -> fast engine;
          pages with tables, columns or little text (scanned) -> rich engine; DOCX -> rich
- fast:   fast engine only (where it supports the file type)
- rich:   rich engine only
The evaluation (B15 report) compares the three and decides which one we keep.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ingestion.extraction.base import Engine, ExtractedPage, ExtractionError, PageAnalyser

STRATEGIES = {"hybrid", "fast", "rich"}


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
) -> Document:
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown extraction strategy {strategy!r}")

    if file_type == "pdf" and isinstance(fast, PageAnalyser):
        count = fast.page_count(path)
        if count > max_pages:
            raise ExtractionError(f"The document has more than {max_pages} pages.")
        if count == 0:
            raise ExtractionError("The document has no pages.")

    if strategy == "fast" and fast.supports(file_type):
        pages = fast.extract(path, file_type)
    elif strategy == "hybrid" and file_type == "pdf" and isinstance(fast, PageAnalyser):
        pages = _hybrid(path, fast, rich)
    else:
        pages = rich.extract(path, file_type)

    pages.sort(key=lambda page: page.number or 0)
    if not any(page.markdown.strip() for page in pages):
        raise ExtractionError("No text could be found in the document.")
    markdown = join_pages(pages)
    return Document(markdown, pages)


def _hybrid(path: Path, fast: PageAnalyser, rich: Engine) -> list[ExtractedPage]:
    infos = fast.analyse(path)
    rich_pages = {info.number: info.reasons for info in infos if info.reasons}
    fast_numbers = [info.number for info in infos if info.number not in rich_pages]

    pages = fast.extract(path, "pdf", fast_numbers) if fast_numbers else []
    if rich_pages:
        for page in rich.extract(path, "pdf", sorted(rich_pages)):
            page.reasons = rich_pages.get(page.number, [])
            pages.append(page)
    return pages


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
