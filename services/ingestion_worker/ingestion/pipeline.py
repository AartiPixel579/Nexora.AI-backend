"""What the ingestion tasks do, step by step (B14 - Kiran).

Contract: docs/contracts/celery-tasks.md. The Celery tasks (tasks.py) only set up the
tenant context and call these functions; tests call them directly with a fake core.
Each function returns a short result word, which is logged and checked by tests.
"""

from __future__ import annotations

import logging
import uuid

from botocore.exceptions import BotoCoreError
from celery.exceptions import SoftTimeLimitExceeded
from django.db import OperationalError

from ingestion.chunk_store import ChunkStore
from ingestion.core_client import CoreClient, CoreUnavailable
from ingestion.crawl import crawl_site
from ingestion.embedding.gemini_embedder import EmbeddingError
from ingestion.extract import extract_file
from ingestion.extraction.base import ExtractionError
from ingestion.indexing import Indexer, pages_from_crawl, pages_from_markdown
from ingestion.pages import CrawlError
from ingestion.storage import RawStorage

logger = logging.getLogger("ingestion.pipeline")

GENERIC_FAILURE = "Something went wrong while reading the source. Please try again later."
TIMEOUT_FAILURE = "Reading the source took too long."
NO_TEXT_FAILURE = "No readable text was found in this source."
# Outages: the task tries again later (tasks.py); after the last try the source is "failed"
OUTAGES = (CoreUnavailable, BotoCoreError, EmbeddingError, OperationalError)


def ingest_source(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    *,
    core: CoreClient,
    storage: RawStorage,
    fetch=crawl_site,
    extract=extract_file,
    indexer: Indexer | None = None,
) -> str:
    """ingestion.ingest_source: read (B14 crawl / B15 extraction), then chunk, embed and
    store (B16) and report "ready" with the counters. Fast-first ("partially_ready" and the
    rich pass in the background) comes with B15 part 3 (decision 0015)."""
    indexer = indexer or Indexer()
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
    if source["type"] not in {"url", "file"}:
        # learned answers are added in B16
        logger.warning("Source %s has type %s: not handled yet", source_id, source["type"])
        return "not_supported_yet"

    if not core.update_status(source_id, version, "ingesting"):
        return "outdated"

    if not indexer.store.start_version(tenant_id, source_id, version):
        logger.info("Source %s v%s: a newer version started or it was deleted", source_id, version)
        return "outdated"

    try:
        if source["type"] == "url":
            # A list, not the crawler's generator: saved first, then turned into text
            pages = list(fetch(source["url"], source.get("crawl")))
            manifest = storage.save_crawl(tenant_id, source_id, version, source["url"], pages)
            saved = f"{manifest['page_count']} raw page(s)"
            texts = pages_from_crawl(pages)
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
    if result.chunk_count == 0:
        core.update_status(source_id, version, "failed", status_detail=NO_TEXT_FAILURE)
        return "failed"
    if not core.update_status(
        source_id, version, "ready",
        chunk_count=result.chunk_count, pages_total=result.pages_total,
        pages_ready=result.pages_ready, pages_failed=result.pages_failed,
    ):  # fmt: skip
        return "outdated"
    # Only after "ready" (core switches active_version then): remove the other versions
    removed = indexer.store.delete_source(tenant_id, source_id, keep_version=version)
    logger.info(
        "Source %s v%s ready: %s chunk(s), pages %s/%s (failed %s); %s old chunk(s) removed",
        source_id, version, result.chunk_count, result.pages_ready, result.pages_total,
        result.pages_failed, removed,
    )  # fmt: skip
    return "ready"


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
    """ingestion.delete_source: mark deleted + chunks (B16), raw files (B14), then core's row."""
    chunks = (store or ChunkStore()).mark_deleted(tenant_id, source_id)
    logger.info("Deleted %s chunk(s) of source %s", chunks, source_id)
    deleted = storage.delete_source(tenant_id, source_id)
    logger.info("Deleted %s raw file(s) of source %s", deleted, source_id)
    if not core.delete_source(source_id):
        logger.warning("core refused to delete source %s (not in status deleting)", source_id)
        return "core_refused"
    return "deleted"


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
