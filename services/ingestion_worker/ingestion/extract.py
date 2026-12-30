"""Extract the text of an uploaded file from the Celery task (B15 - Kiran).

1. Download the file from our storage. core-service (B13) stores uploads at
   tenants/{tenant_id}/sources/{source_id}/originals/v{n}/{file}; only that folder is read.
2. Check size and type (the first bytes, not only the name)
3. Run ingestion/extraction/run.py in a new process, with a time limit
4. Return the Markdown text and the report (engine, time and characters per page)

Fast first (decision 0015): first_pass_file() reads what the fast engine can read now and
says which pages are left; rich_batch_file() lets the rich engine read a few of those pages
(an ingestion.rich_pages batch). extract_file() reads everything at once (no longer used by
the worker's jobs).

PDF and DOCX files found on a website (decision 0025) are read the same way, from the
crawl's raw files (first_pass_crawled / rich_batch_crawled): only that version's raw
folder is read, at most CRAWL_MAX_FILE_BYTES, and only the first `max_pages` pages (the
plan's website_file_pages).
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings

from ingestion.extraction.base import FILE_TYPES, ExtractionError
from ingestion.storage import RawStorage, crawl_raw_prefix, originals_prefix

logger = logging.getLogger("ingestion.extract")

EXTRA_SECONDS = 60  # time for the extraction process to start (loading models) and stop
# How each file type starts (decision 0041 adds tables and pictures). CSV is plain text: no
# fixed start, but it must not contain NUL bytes (a binary file renamed to .csv).
MAGIC = {
    "pdf": (b"%PDF-",),
    "docx": (b"PK\x03\x04",),
    "xlsx": (b"PK\x03\x04",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpeg": (b"\xff\xd8\xff",),
    "webp": (b"RIFF",),  # + "WEBP" at bytes 8-11, checked in _looks_like
}


@dataclass
class Extraction:
    markdown: str
    report: dict
    rich_pages: list[int] = field(default_factory=list)  # first pass: left for pass 2


@dataclass
class RichPage:
    number: int
    markdown: str  # empty: the rich engine could not read it (keep the pass-1 text)
    flags: list[str]


def extract_file(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    object_key: str,
    content_type: str,
    *,
    storage: RawStorage,
) -> Extraction:
    """The whole document at once."""
    with _prepared(tenant_id, source_id, object_key, content_type, storage) as (out, config):
        _run_config(out, config)
        report = _report(out)
        return Extraction((out / "document.md").read_text(encoding="utf-8"), report)


def first_pass_crawled(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    key: str,
    content_type: str,
    *,
    max_pages: int,
    storage: RawStorage,
) -> Extraction:
    """Pass 1 for a PDF/DOCX saved by the crawl of this version (0025)."""
    with _prepared_crawled(
        tenant_id, source_id, version, key, content_type, max_pages, storage
    ) as (out, config):
        _run_config(out, {**config, "mode": "first_pass"})
        report = _report(out)
        markdown = (out / "document.md").read_text(encoding="utf-8")
        return Extraction(markdown, report, [int(n) for n in report.get("rich_pages", [])])


def rich_batch_crawled(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    key: str,
    content_type: str,
    pages: list[int],
    *,
    max_pages: int,
    storage: RawStorage,
) -> list[RichPage]:
    """Pass 2 for a few pages of a crawled PDF (page numbers within the file)."""
    with _prepared_crawled(
        tenant_id, source_id, version, key, content_type, max_pages, storage
    ) as (out, config):
        _run_config(out, {**config, "mode": "rich_batch", "pages": sorted(pages)})
        _report(out)
        found = json.loads((out / "pages.json").read_text(encoding="utf-8"))
        return [RichPage(int(p["number"]), p["markdown"], list(p["flags"])) for p in found]


def first_pass_file(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    object_key: str,
    content_type: str,
    *,
    storage: RawStorage,
) -> Extraction:
    """Pass 1: the pages the fast engine reads now (DOCX: everything) + `rich_pages`."""
    with _prepared(tenant_id, source_id, object_key, content_type, storage) as (out, config):
        _run_config(out, {**config, "mode": "first_pass"})
        report = _report(out)
        markdown = (out / "document.md").read_text(encoding="utf-8")
        return Extraction(markdown, report, [int(n) for n in report.get("rich_pages", [])])


def rich_batch_file(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    object_key: str,
    content_type: str,
    pages: list[int],
    *,
    storage: RawStorage,
) -> list[RichPage]:
    """Pass 2 for a few pages: every asked page comes back, empty where it was not read."""
    with _prepared(tenant_id, source_id, object_key, content_type, storage) as (out, config):
        _run_config(out, {**config, "mode": "rich_batch", "pages": sorted(pages)})
        _report(out)
        found = json.loads((out / "pages.json").read_text(encoding="utf-8"))
        return [RichPage(int(p["number"]), p["markdown"], list(p["flags"])) for p in found]


@contextmanager
def _prepared(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    object_key: str,
    content_type: str,
    storage: RawStorage,
) -> Iterator[tuple[Path, dict]]:
    """An uploaded file of the source (its originals folder only)."""
    with _downloaded(
        object_key,
        content_type,
        storage,
        allowed_prefix=originals_prefix(tenant_id, source_id),
        max_bytes=settings.EXTRACTION_MAX_FILE_BYTES,
        max_pages=settings.EXTRACTION_MAX_PAGES,
    ) as prepared:
        yield prepared


@contextmanager
def _prepared_crawled(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    key: str,
    content_type: str,
    max_pages: int,
    storage: RawStorage,
) -> Iterator[tuple[Path, dict]]:
    """A file the crawl of this version saved (its raw folder only)."""
    with _downloaded(
        key,
        content_type,
        storage,
        allowed_prefix=crawl_raw_prefix(tenant_id, source_id, version),
        max_bytes=settings.CRAWL_MAX_FILE_BYTES,
        max_pages=max(1, min(int(max_pages), settings.EXTRACTION_MAX_PAGES)),
    ) as (out, config):
        if config["file_type"] == "pdf":
            _keep_first_pages(Path(config["path"]), config["max_pages"])
        yield out, config


def _keep_first_pages(path: Path, max_pages: int) -> None:
    """A website file longer than the plan allows is read up to that page (0025), instead of
    being refused like an upload that is too long."""
    import pymupdf

    try:
        document = pymupdf.open(path)
    except Exception as exc:  # not a readable PDF: the reader says so in plain words
        logger.info("Website file could not be opened to count its pages: %s", exc)
        return
    with document:
        if document.needs_pass or document.page_count <= max_pages:
            return
        logger.info(
            "Website file has %s pages: reading the first %s", document.page_count, max_pages
        )
        document.select(list(range(max_pages)))
        shortened = path.with_name(f"short-{path.name}")
        document.save(shortened)
    shortened.replace(path)


@contextmanager
def _downloaded(
    object_key: str,
    content_type: str,
    storage: RawStorage,
    *,
    allowed_prefix: str,
    max_bytes: int,
    max_pages: int,
) -> Iterator[tuple[Path, dict]]:
    """Download and check the file into a temporary folder; yield the folder and the job's
    config. The folder (with the file) is deleted afterwards."""
    file_type = FILE_TYPES.get(content_type)
    if file_type is None:
        raise ExtractionError("This file type is not supported.")
    if not object_key or not object_key.startswith(allowed_prefix):
        # Only this source's own files, never another tenant's or source's file
        logger.warning("Object key outside the allowed folder: %r", object_key)
        raise ExtractionError("The uploaded file could not be found.")

    with tempfile.TemporaryDirectory(prefix="extract-") as work:
        out = Path(work)
        path = out / f"document.{file_type}"
        storage.download_file(object_key, path, max_bytes=max_bytes)
        with path.open("rb") as file:
            if not _looks_like(file.read(4096), file_type):
                raise ExtractionError(f"The file is not a valid {file_type.upper()} file.")

        yield out, {
            "path": str(path),
            "file_type": file_type,
            "strategy": settings.EXTRACTION_STRATEGY,
            "fast_engine": settings.EXTRACTION_FAST_ENGINE,
            "rich_engine": settings.EXTRACTION_RICH_ENGINE,
            "docx_engine": settings.EXTRACTION_DOCX_ENGINE,
            "complex_scripts_to_rich": settings.EXTRACTION_COMPLEX_SCRIPTS_TO_RICH,
            "fallback_ocr": settings.EXTRACTION_FALLBACK_OCR,
            # No secrets here: GEMINI_API_KEY is read from the environment by the engine
            "options": {
                "ocr_languages": settings.EXTRACTION_OCR_LANGUAGES,
                "artifacts_path": settings.DOCLING_ARTIFACTS_PATH,
                "timeout_seconds": settings.EXTRACTION_MAX_SECONDS,
                "gemini_model": settings.GEMINI_MODEL,
                "gemini_pages_per_call": settings.GEMINI_PAGES_PER_CALL,
                "gemini_timeout_seconds": settings.GEMINI_TIMEOUT_SECONDS,
                "gemini_min_seconds_between_calls": settings.GEMINI_MIN_SECONDS_BETWEEN_CALLS,
                "gemini_thinking_level": settings.GEMINI_THINKING_LEVEL,
                "gemini_temperature": settings.GEMINI_TEMPERATURE,
            },
            "max_pages": max_pages,
            "out_dir": str(out),
        }


def _looks_like(start: bytes, file_type: str) -> bool:
    """The first bytes match the file type (not only the name)."""
    if file_type == "csv":
        return b"\x00" not in start
    if file_type == "webp" and start[8:12] != b"WEBP":
        return False
    return start.startswith(MAGIC[file_type])


def _run_config(out: Path, config: dict) -> None:
    config_path = out / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    _run(config_path)


def _report(out: Path) -> dict:
    """The process's report, or its error as an ExtractionError (a plain message)."""
    if (out / "error.json").exists():
        raise ExtractionError(json.loads((out / "error.json").read_text())["message"])
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    logger.info(
        "Extracted %s page(s) in %ss: %s (AI tokens in/out: %s/%s, flagged pages: %s)",
        report["page_count"],
        report["seconds"],
        report["pages_per_engine"],
        report.get("input_tokens", 0),
        report.get("output_tokens", 0),
        report.get("flagged_pages", 0),
    )
    return report


def _run(config_path: Path) -> None:
    command = [sys.executable, "-m", "ingestion.extraction.run", str(config_path)]
    process = subprocess.Popen(
        command,
        cwd=settings.BASE_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        output, _ = process.communicate(timeout=settings.EXTRACTION_MAX_SECONDS + EXTRA_SECONDS)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.communicate()
        raise ExtractionError("Reading the document took too long.") from exc
    finally:
        if process.poll() is None:  # e.g. Celery's time limit interrupted us
            process.kill()
            process.wait()

    if process.returncode != 0:
        logger.error("Extraction process failed (exit %s):\n%s", process.returncode, output[-4000:])
        raise ExtractionError(
            "Something went wrong while reading the document. Please try again later."
        )
