"""What the ingestion tasks do, step by step (B14 - Kiran).

Contract: docs/contracts/celery-tasks.md. The Celery tasks (tasks.py) only set up the
tenant context and call these functions; tests call them directly with a fake core.
Each function returns a short result word, which is logged and checked by tests.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from botocore.exceptions import BotoCoreError
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.db import OperationalError

from ingestion.chunk_store import ChunkStore, PageUpdate
from ingestion.core_client import CoreClient, CoreUnavailable
from ingestion.crawl import crawl_site
from ingestion.embedding.gemini_embedder import EmbeddingError
from ingestion.extract import (
    RichPage,
    first_pass_crawled,
    first_pass_file,
    rich_batch_crawled,
    rich_batch_file,
)
from ingestion.extraction.base import FILE_TYPES, ExtractionError
from ingestion.indexing import (
    Indexer,
    PageText,
    pages_from_crawl,
    pages_from_learned_answer,
    pages_from_markdown,
)
from ingestion.pages import CrawlError
from ingestion.storage import RawStorage

logger = logging.getLogger("ingestion.pipeline")

GENERIC_FAILURE = "Something went wrong while reading the source. Please try again later."
TIMEOUT_FAILURE = "Reading the source took too long."
NO_TEXT_FAILURE = "No readable text was found in this source."
# Outages: the task tries again later (tasks.py); after the last try the source is "failed"
OUTAGES = (CoreUnavailable, BotoCoreError, EmbeddingError, OperationalError)
RICH_QUEUE = "ingestion-rich"  # pass 2 (decision 0015; celery-tasks.md)
RICH_BATCH_PAGES = 5
# Pages read per website file when core does not send the plan's limit (0025: free plan)
DEFAULT_WEBSITE_FILE_PAGES = 20


def ingest_source(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    *,
    core: CoreClient,
    storage: RawStorage,
    fetch=crawl_site,
    extract=first_pass_file,
    extract_crawled=first_pass_crawled,
    indexer: Indexer | None = None,
    send_batch=None,
) -> str:
    """ingestion.ingest_source, pass 1 (decision 0015): read what can be read now (crawl,
    or the fast engine; DOCX completely), chunk, embed and store it as revision 1, report
    partially_ready, and send the pages left for the rich engine to `ingestion-rich` in
    batches. Without such pages the job ends here with "ready"."""
    indexer = indexer or Indexer()
    send_batch = send_batch or send_rich_batch
    source = core.get_source(source_id)
    if source is None:
        logger.info("Source %s no longer exists; nothing to do", source_id)
        return "source_gone"
    if source["version"] != version or source["status"] == "deleting":
        logger.info(
            "Outdated job for source %s (job v%s, source v%s, status %s)",
            source_id,
            version,
            source["version"],
            source["status"],
        )
        return "outdated"
    if source["type"] not in {"url", "file", "learned_answer"}:
        logger.warning("Source %s has type %s: not handled", source_id, source["type"])
        return "not_supported"

    # First claim the version here, then tell core: a late job must never leave the source
    # "ingesting" (it would stay there, e.g. after "make an older version live", 0027)
    store = indexer.store
    if not store.start_version(tenant_id, source_id, version, _time(source.get("approved_at"))):
        logger.info(
            "Source %s v%s: a later approval already started, or it was deleted",
            source_id,
            version,
        )
        return "outdated"

    if not core.update_status(source_id, version, "ingesting"):
        return "outdated"

    earlier = store.progress(tenant_id, source_id, version)
    if earlier.pages_total:
        # This job ran before (Celery delivers again after a restart): pass 1 is done. Do not
        # read again (that would undo the rich pass); report and send what is still open.
        logger.info("Source %s v%s: pass 1 already done", source_id, version)
        pending = store.pending_pages(tenant_id, source_id, version)
        return _report(
            core, store, tenant_id, source_id, version, earlier, pending, send_batch,
            kind=source["type"],
        )  # fmt: skip

    rich_pages: list[int] = []
    try:
        if source["type"] == "url":
            # A list, not the crawler's generator: saved first, then turned into text
            pages = list(fetch(source["url"], source.get("crawl")))
            manifest = storage.save_crawl(tenant_id, source_id, version, source["url"], pages)
            saved = f"{manifest['page_count']} raw page(s)"
            texts = pages_from_crawl(pages)
            # PDF and DOCX files of the website (0025): numbered after the web pages
            file_texts, rich_pages, file_map = _read_website_files(
                tenant_id, source_id, version, manifest,
                first_page=len(texts) + 1,
                max_pages=website_file_pages(source),
                storage=storage, read=extract_crawled,
            )  # fmt: skip
            if file_map:
                storage.save_file_map(tenant_id, source_id, version, file_map)
            texts += file_texts
        elif source["type"] == "learned_answer":
            # Decision 0013: question + answer from core, no file and no pages
            texts = pages_from_learned_answer(source.get("content"))
            saved = "a learned answer"
        else:
            extraction = extract(
                tenant_id,
                source_id,
                source["object_key"],
                source["content_type"],
                storage=storage,
            )
            storage.save_extraction(
                tenant_id, source_id, version, extraction.markdown, extraction.report
            )
            saved = f"the text of {extraction.report['page_count']} page(s)"
            texts = pages_from_markdown(extraction.markdown)
            rich_pages = list(extraction.rich_pages)
        logger.info("Saved %s for source %s v%s", saved, source_id, version)
        result = indexer.index(tenant_id, source_id, version, texts, title=source.get("name") or "")
    except (CrawlError, ExtractionError) as exc:
        logger.info("Reading source %s failed: %s", source_id, exc)
        core.update_status(source_id, version, "failed", status_detail=str(exc))
        return "failed"
    except SoftTimeLimitExceeded:
        core.update_status(source_id, version, "failed", status_detail=TIMEOUT_FAILURE)
        return "failed"
    except OUTAGES:
        raise  # an outage: the task tries again later (tasks.py)
    except Exception:
        # A bug or an outage: details only in the log, a plain message for the client
        logger.exception("Unexpected error while ingesting source %s", source_id)
        core.update_status(source_id, version, "failed", status_detail=GENERIC_FAILURE)
        raise

    if result.outdated:
        logger.info(
            "Source %s v%s: stopped, a newer version or a delete came in", source_id, version
        )
        return "outdated"

    if result.pages_total is None:  # DOCX and learned answers: no pages, one pass
        if result.chunk_count == 0:
            core.update_status(source_id, version, "failed", status_detail=NO_TEXT_FAILURE)
            return "failed"
        if not core.update_status(source_id, version, "ready", chunk_count=result.chunk_count):
            return "outdated"
        _remove_other_versions(store, tenant_id, source_id, version)
        return "ready"

    later = set(rich_pages)
    updates = [
        PageUpdate(
            page.page_number,
            searchable=result.written.get(page.page_number, 0) > 0,
            rich_pending=page.page_number in later,
        )
        for page in texts
    ]
    progress = store.record_pages(tenant_id, source_id, version, updates)
    if progress is None:
        return "outdated"
    pending = sorted(later & {page.page_number for page in texts})
    return _report(
        core, store, tenant_id, source_id, version, progress, pending, send_batch,
        kind=source["type"],
    )  # fmt: skip


def rich_pages(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    pages: list[int],
    *,
    core: CoreClient,
    storage: RawStorage,
    read=rich_batch_file,
    read_crawled=rich_batch_crawled,
    indexer: Indexer | None = None,
    last_attempt: bool = False,
) -> str:
    """ingestion.rich_pages, pass 2 (decision 0015): the rich engine reads a few pages, their
    revision-1 chunks are replaced by revision-2 chunks, and the counters go to core. The
    batch that finishes the last open page sends "ready". While the rich engine is not
    available the batch is tried again later (RichUnavailable); on the last attempt the
    pages it could not read are given up: they keep their pass-1 text, or count as failed."""
    indexer = indexer or Indexer()
    store = indexer.store
    source = core.get_source(source_id)
    if source is None:
        logger.info("Source %s no longer exists; nothing to do", source_id)
        return "source_gone"
    if source["version"] != version or source["status"] == "deleting":
        logger.info("Outdated rich batch for source %s v%s", source_id, version)
        return "outdated"
    if source["type"] not in {"file", "url"}:
        logger.warning("Rich batch for source %s of type %s: ignored", source_id, source["type"])
        return "outdated"

    asked = sorted(set(pages))
    try:
        if source["type"] == "url":  # pages of PDF files found on the website (0025)
            found = _read_website_file_pages(
                tenant_id, source_id, version, asked, storage=storage, read=read_crawled
            )
        else:
            found = read(
                tenant_id,
                source_id,
                source["object_key"],
                source["content_type"],
                asked,
                storage=storage,
            )
    except (ExtractionError, SoftTimeLimitExceeded) as exc:
        logger.warning("Rich batch %s of source %s not read: %s", asked, source_id, exc)
        if not last_attempt:
            raise RichUnavailable(str(exc)) from exc
        found = []
    if not last_attempt and any(
        not page.markdown.strip() and "failed" in page.flags for page in found
    ):
        # "failed": the service did not answer (not "nothing readable on the page")
        raise RichUnavailable(f"pages {asked} of source {source_id}")

    addresses = (
        _file_page_addresses(storage.read_file_map(tenant_id, source_id, version))
        if source["type"] == "url"
        else {}
    )
    texts = [
        PageText(page.number, page.markdown, *addresses.get(page.number, ("", None)))
        for page in found
        if page.markdown.strip()
    ]
    result = indexer.index(
        tenant_id, source_id, version, texts, title=source.get("name") or "", revision=2
    )
    if result.outdated:
        return "outdated"
    updates = [PageUpdate(number, searchable=result.written.get(number, 0) > 0) for number in asked]
    progress = store.record_pages(tenant_id, source_id, version, updates)
    if progress is None:
        return "outdated"
    logger.info(
        "Rich batch %s of source %s v%s: %s page(s) improved", asked, source_id, version,
        sum(1 for update in updates if update.searchable),
    )  # fmt: skip
    return _report(
        core, store, tenant_id, source_id, version, progress, [], None, kind=source["type"]
    )


def check_version(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    *,
    core: CoreClient,
    store: ChunkStore | None = None,
    send_batch=None,
) -> str:
    """The check for stuck versions (decision 0015, "Consequences"; resend_stuck_versions):
    pages still open -> report the counters again and send their rich batches again (safe
    twice); finished, but core does not say ready -> send "ready" again."""
    store = store or ChunkStore()
    source = core.get_source(source_id)
    if source is None or source["version"] != version or source["status"] == "deleting":
        return "outdated"
    pending = store.pending_pages(tenant_id, source_id, version)
    progress = store.progress(tenant_id, source_id, version)
    if not pending and (not progress.finished or source["status"] in {"ready", "failed"}):
        return "ok"
    logger.warning(
        "Source %s v%s looks stuck (core: %s, %s page(s) open): reporting again",
        source_id, version, source["status"], len(pending),
    )  # fmt: skip
    return _report(
        core, store, tenant_id, source_id, version, progress, pending,
        send_batch or send_rich_batch, kind=source["type"],
    )  # fmt: skip


def website_file_pages(source: dict) -> int:
    """Pages read per website file: the plan's limit from core (0025), within the document
    limit; the free plan's value when core does not send it."""
    value = (source.get("crawl") or {}).get("website_file_pages", DEFAULT_WEBSITE_FILE_PAGES)
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = DEFAULT_WEBSITE_FILE_PAGES
    return max(1, min(number, settings.EXTRACTION_MAX_PAGES))


def _read_website_files(
    tenant_id, source_id, version, manifest: dict, *, first_page: int, max_pages: int,
    storage: RawStorage, read,
) -> tuple[list[PageText], list[int], list[dict]]:  # fmt: skip
    """Pass 1 for the website's PDF and DOCX files (0025). Their pages get numbers after the
    web pages; each page's address is the file's (PDF: with #page=N, which browsers open at
    that page). A file that cannot be read is skipped; the rest of the website still counts.
    Returns the pages, the page numbers left for the rich engine, and the file map."""
    texts: list[PageText] = []
    rich: list[int] = []
    files: list[dict] = []
    number = first_page
    for entry in manifest.get("pages", []):
        content_type = entry.get("content_type")
        if content_type not in FILE_TYPES:
            continue
        address = entry.get("final_url") or entry.get("url")
        try:
            extraction = read(
                tenant_id, source_id, version, entry["key"], content_type,
                max_pages=max_pages, storage=storage,
            )  # fmt: skip
        except ExtractionError as exc:
            logger.info("Website file of source %s not read: %s", source_id, exc)
            continue
        title = _file_title(address)
        file_pages = pages_from_markdown(extraction.markdown)
        if len(file_pages) == 1 and file_pages[0].page_number is None:  # DOCX: no pages
            texts.append(PageText(number, file_pages[0].markdown, title, address))
            files.append(_file_entry(entry, address, title, number, 1, max_pages, paged=False))
            number += 1
            continue
        count = int(extraction.report.get("page_count") or len(file_pages))
        for page in file_pages:
            texts.append(
                PageText(
                    number + page.page_number - 1,
                    page.markdown,
                    title,
                    f"{address}#page={page.page_number}",
                )
            )
        rich += [number + n - 1 for n in extraction.rich_pages if 1 <= n <= count]
        files.append(_file_entry(entry, address, title, number, count, max_pages, paged=True))
        number += count
    return texts, rich, files


def _file_entry(entry, address, title, first, count, max_pages, *, paged: bool) -> dict:
    return {
        "key": entry["key"],
        "content_type": entry["content_type"],
        "url": address,
        "title": title,
        "first_page": first,
        "page_count": count,
        "paged": paged,
        "max_pages": max_pages,
    }


def _file_title(address: str) -> str:
    """'https://site/docs/Price%20List.pdf' -> 'Price List.pdf'"""
    name = PurePosixPath(unquote(urlsplit(address or "").path)).name
    return name or address or ""


def _file_page_addresses(files: list[dict]) -> dict[int, tuple[str, str]]:
    """Page number -> (title, address) for every page of the website's files."""
    found = {}
    for file in files:
        for offset in range(int(file["page_count"])):
            address = f"{file['url']}#page={offset + 1}" if file.get("paged") else file["url"]
            found[int(file["first_page"]) + offset] = (file["title"], address)
    return found


def _read_website_file_pages(tenant_id, source_id, version, asked, *, storage, read) -> list:
    """The rich engine reads the asked pages of the website's PDFs, file by file."""
    found = []
    for file in storage.read_file_map(tenant_id, source_id, version):
        if not file.get("paged"):
            continue
        first, count = int(file["first_page"]), int(file["page_count"])
        local = [n - first + 1 for n in asked if first <= n < first + count]
        if not local:
            continue
        for page in read(
            tenant_id, source_id, version, file["key"], file["content_type"], local,
            max_pages=int(file["max_pages"]), storage=storage,
        ):  # fmt: skip
            found.append(RichPage(first + page.number - 1, page.markdown, page.flags))
    return found


class RichUnavailable(Exception):
    """The rich engine could not read the batch now: the task tries again later."""


def send_rich_batch(tenant_id: uuid.UUID, source_id: uuid.UUID, version: int, pages) -> None:
    from celery import current_app

    current_app.send_task(
        "ingestion.rich_pages",
        kwargs={
            "tenant_id": str(tenant_id),
            "source_id": str(source_id),
            "version": version,
            "pages": list(pages),
        },
        queue=RICH_QUEUE,
    )


def _report(
    core, store, tenant_id, source_id, version, progress, pending, send_batch, *, kind: str
) -> str:
    """Tell core where the version stands (celery-tasks.md, steps 3-6) and send the rich
    batches for `pending`. "ready" may be sent more than once (a batch delivered again):
    core accepts the same status again, and removing the other versions is safe to repeat."""
    counters = {
        "chunk_count": progress.chunk_count,
        "pages_total": progress.pages_total,
        "pages_ready": progress.pages_ready,
        "pages_failed": progress.pages_failed,
    }
    if progress.pages_pending == 0:
        if progress.pages_ready == 0:  # nothing searchable, also after the rich pass
            core.update_status(source_id, version, "failed", status_detail=NO_TEXT_FAILURE)
            return "failed"
        if not core.update_status(
            source_id, version, "ready",
            status_detail=_unread_pages(store, tenant_id, source_id, version, progress, kind),
            **counters,
        ):  # fmt: skip
            return "outdated"
        _remove_other_versions(store, tenant_id, source_id, version)
        logger.info(
            "Source %s v%s ready: %s chunk(s), pages %s/%s (failed %s)", source_id, version,
            progress.chunk_count, progress.pages_ready, progress.pages_total,
            progress.pages_failed,
        )  # fmt: skip
        return "ready"

    status = "ingesting"
    if progress.pages_ready:
        if not core.update_status(source_id, version, "partially_ready", **counters):
            return "outdated"
        status = "partially_ready"
    if send_batch is not None:
        for start in range(0, len(pending), RICH_BATCH_PAGES):
            send_batch(tenant_id, source_id, version, pending[start : start + RICH_BATCH_PAGES])
        logger.info(
            "Source %s v%s: %s, %s page(s) sent to the rich engine", source_id, version,
            status, len(pending),
        )  # fmt: skip
    return status


def _unread_pages(store, tenant_id, source_id, version, progress, kind: str) -> str | None:
    """A plain sentence for the client when some pages could not be read (0015)."""
    if not progress.pages_failed:
        return None
    if kind == "url":  # web pages are numbered in crawl order: a count means more to clients
        if progress.pages_failed == 1:
            return "1 page of the website had no readable text."
        return f"{progress.pages_failed} pages of the website had no readable text."
    failed = store.failed_pages(tenant_id, source_id, version)
    shown = ", ".join(str(n) for n in failed[:10]) + (" ..." if len(failed) > 10 else "")
    if len(failed) == 1:
        return f"Page {shown} could not be read."
    return f"Pages {shown} could not be read."


def _remove_other_versions(store, tenant_id, source_id, version) -> None:
    # Only after "ready" (core switches active_version then): remove the other versions
    removed = store.delete_source(tenant_id, source_id, keep_version=version)
    if removed:
        logger.info("Source %s: %s chunk(s) of older versions removed", source_id, removed)


def report_failure(core: CoreClient, source_id: uuid.UUID, version: int) -> None:
    """Last attempt failed because of an outage: tell core, if core can be reached at all."""
    try:
        core.update_status(source_id, version, "failed", status_detail=GENERIC_FAILURE)
    except Exception:
        logger.exception("Could not report the failure of source %s to core", source_id)


def delete_source(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    *,
    core: CoreClient,
    storage: RawStorage,
    store: ChunkStore | None = None,
) -> str:
    """ingestion.delete_source: mark deleted + chunks (B16), the files made from it (B14) but
    not the originals, then core marks it deleted - it can be restored (decision 0034)."""
    # core's time of the approved delete: only a job approved later (a restore) may start
    source = core.get_source(source_id)
    deleted_at = _time(source.get("deleted_at")) if source else None
    chunks = (store or ChunkStore()).mark_deleted(tenant_id, source_id, deleted_at)
    logger.info("Deleted %s chunk(s) of source %s", chunks, source_id)
    deleted = storage.delete_derived(tenant_id, source_id)
    logger.info("Deleted %s file(s) made from source %s (originals kept)", deleted, source_id)
    if not core.delete_source(source_id):
        logger.warning("core refused to delete source %s (not in status deleting)", source_id)
        return "core_refused"
    return "deleted"


def purge_source(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    *,
    core: CoreClient,
    storage: RawStorage,
    store: ChunkStore | None = None,
) -> str:
    """ingestion.purge_source (decision 0034): the restore time is over - every file goes,
    then core removes the row. core sends this only once the source is due, and its answer
    to `purged` is the final word (no clock comparison here); a source restored in the
    meantime is never touched."""
    source = core.get_source(source_id)
    if source is None:
        return "gone"
    if source.get("status") != "deleted":
        logger.warning("Source %s is not deleted (any more): not removed", source_id)
        return "not_due"
    chunks = (store or ChunkStore()).mark_deleted(
        tenant_id, source_id, _time(source.get("deleted_at"))
    )
    deleted = storage.delete_source(tenant_id, source_id)
    logger.info("Removed source %s for good: %s chunk(s), %s file(s)", source_id, chunks, deleted)
    if not core.purged(source_id):
        logger.warning("core refused to remove source %s", source_id)
        return "core_refused"
    return "removed"


def delete_tenant_storage(
    tenant_id: uuid.UUID, *, storage: RawStorage, store: ChunkStore | None = None
) -> str:
    """ingestion.delete_tenant_storage: raw files (B14) and the chunks partition (B16)."""
    deleted = storage.delete_tenant(tenant_id)
    dropped = (store or ChunkStore()).drop_tenant(tenant_id)
    logger.info(
        "Deleted %s raw file(s) of the tenant; chunks partition dropped: %s", deleted, dropped
    )
    return "deleted"


def _time(value: str | None) -> datetime | None:
    """core's ISO time ("2026-12-24T06:05:30.253258Z") as an aware datetime; None if missing."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        logger.warning("core sent an unreadable time: %r", value)
        return None
