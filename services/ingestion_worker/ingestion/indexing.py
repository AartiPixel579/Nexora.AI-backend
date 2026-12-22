"""Pages → chunks → embeddings → stored chunks (B16 - Kiran).

    pages = pages_from_crawl(crawled_pages)          # web pages: clean text (0019) per page
    pages = pages_from_markdown(extraction.markdown) # PDF: B15's "<!-- page N -->" markers
    result = Indexer().index(tenant_id, source_id, version, pages, title="Help centre")

A page with no chunks (empty, or not readable) counts as failed. Embeddings: Gemini
`gemini-embedding-001` at 768 dimensions, RETRIEVAL_DOCUMENT (decision 0017), the same keys
as the Gemini reader (free tier = public test documents only; Vertex AI in production, one
text per call there). All chunks are embedded first, then stored page by page; a page is
written only while this version is still current and the source not deleted (ChunkStore).
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field

from django.conf import settings

from ingestion.chunk_store import ChunkStore, StoredChunk
from ingestion.chunking import split_markdown
from ingestion.embedding.gemini_embedder import DOCUMENT, GeminiEmbedder
from ingestion.pages import Page
from ingestion.web_text import page_to_text

EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIMENSIONS = 768
PAGE_MARKER = re.compile(r"^<!-- page (\d+) -->\s*$", re.MULTILINE)
HTML_TYPES = {"text/html", "application/xhtml+xml"}


LEARNED_TITLE_CHARS = 300  # a learned answer's question as the chunks' title


@dataclass(frozen=True)
class PageText:
    page_number: int | None  # None: DOCX (no pages)
    markdown: str
    title: str = ""
    url: str | None = None


@dataclass(frozen=True)
class IndexResult:
    chunk_count: int
    pages_total: int | None  # None for documents without pages (DOCX)
    pages_ready: int | None
    pages_failed: int | None
    outdated: bool = False  # a newer version started, or the source was deleted
    written: dict[int | None, int] = field(default_factory=dict)  # chunks per page number


def pages_from_crawl(pages: Iterable[Page]) -> list[PageText]:
    """Every saved HTML page is a page, numbered in crawl order (0019: clean Markdown)."""
    result = []
    for page in pages:
        if page.content_type.split(";")[0].strip().lower() not in HTML_TYPES:
            continue
        text = page_to_text(page.body, page_address=page.final_url)
        result.append(PageText(len(result) + 1, text.markdown, text.title, page.final_url))
    return result


def pages_from_markdown(markdown: str) -> list[PageText]:
    """B15's Markdown, cut at its page markers; without markers (DOCX) one page-less text."""
    markers = list(PAGE_MARKER.finditer(markdown))
    if not markers:
        return [PageText(None, markdown.strip())]
    pages = []
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(markdown)
        pages.append(PageText(int(marker.group(1)), markdown[marker.end() : end].strip()))
    return pages


def pages_from_learned_answer(content: dict | None) -> list[PageText]:
    """A learned answer (decision 0013) as one page-less text: the question and the answer.

    The question is also the title, so every chunk is embedded with it in front (a visitor's
    question then matches it well, also when a long answer is split). Core stores both after
    its privacy layers (B17): placeholders such as <PHONE_NUMBER_1> are kept as they are.
    No answer -> nothing to search (the source fails with the usual "no readable text")."""
    question = " ".join(str((content or {}).get("question") or "").split())
    answer = str((content or {}).get("answer") or "").strip()
    if not answer:
        return []
    markdown = f"**Question:** {question}\n\n**Answer:** {answer}" if question else answer
    return [PageText(None, markdown, title=question[:LEARNED_TITLE_CHARS])]


def default_embedder() -> GeminiEmbedder:
    vertex = os.environ.get("GEMINI_USE_VERTEX", "").lower() in {"1", "true", "yes"}
    return GeminiEmbedder(
        model=EMBEDDING_MODEL,
        dimensions=EMBEDDING_DIMENSIONS,
        batch_size=1 if vertex else 20,  # Vertex AI: one text per call (0017)
        min_seconds_between_calls=settings.GEMINI_MIN_SECONDS_BETWEEN_CALLS,
    )


class Indexer:
    def __init__(self, store: ChunkStore | None = None, embedder=None):
        self.store = store or ChunkStore()
        self.embedder = embedder

    def index(
        self,
        tenant_id: uuid.UUID,
        source_id: uuid.UUID,
        version: int,
        pages: list[PageText],
        *,
        title: str = "",
        revision: int = 1,
    ) -> IndexResult:
        """revision 1 = pass 1 (fast engine, web pages, DOCX); 2 = the rich pass (0015)."""
        planned = []  # (page, chunks)
        for page in pages:
            chunks = split_markdown(page.markdown, title=page.title or title)
            planned.append((page, chunks))
        texts = [chunk.embed_text for _, chunks in planned for chunk in chunks]
        embedder = self.embedder or default_embedder()
        vectors = iter(embedder.embed(texts, DOCUMENT) if texts else [])
        model = f"{EMBEDDING_MODEL}@{EMBEDDING_DIMENSIONS}"

        chunk_count = ready = failed = 0
        written_per_page: dict[int | None, int] = {}
        for page, chunks in planned:
            stored = [
                StoredChunk(c.index, c.content, next(vectors), section=c.section) for c in chunks
            ]
            written = self.store.replace_page(
                tenant_id, source_id, version, page.page_number, stored,
                embedding_model=model, revision=revision, url=page.url,
            )  # fmt: skip
            if written is None:
                return IndexResult(chunk_count, None, None, None, outdated=True)
            written_per_page[page.page_number] = written
            chunk_count += written
            if written:
                ready += 1
            else:
                failed += 1

        has_pages = any(page.page_number is not None for page in pages)
        if not has_pages:
            return IndexResult(chunk_count, None, None, None, written=written_per_page)
        return IndexResult(chunk_count, len(pages), ready, failed, written=written_per_page)
