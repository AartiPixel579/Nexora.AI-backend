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

from ingestion.core_client import CoreClient, CoreUnavailable
from ingestion.crawl import crawl_site
from ingestion.extract import extract_file
from ingestion.extraction.base import ExtractionError
from ingestion.pages import CrawlError
from ingestion.storage import RawStorage

logger = logging.getLogger("ingestion.pipeline")

GENERIC_FAILURE = "Something went wrong while reading the source. Please try again later."
TIMEOUT_FAILURE = "Reading the source took too long."


def ingest_source(
    tenant_id: uuid.UUID,
    source_id: uuid.UUID,
    version: int,
    *,
    core: CoreClient,
    storage: RawStorage,
    fetch=crawl_site,
    extract=extract_file,
) -> str:
    """ingestion.ingest_source, steps 1-3: url sources (B14) and files (B15); B16 chunks."""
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

    try:
        if source["type"] == "url":
            pages = fetch(source["url"], source.get("crawl"))
            manifest = storage.save_crawl(tenant_id, source_id, version, source["url"], pages)
            saved = f"{manifest['page_count']} raw page(s)"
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
    except (CrawlError, ExtractionError) as exc:
        logger.info("Reading source %s failed: %s", source_id, exc)
        core.update_status(source_id, version, "failed", status_detail=str(exc))
        return "failed"
    except SoftTimeLimitExceeded:
        core.update_status(source_id, version, "failed", status_detail=TIMEOUT_FAILURE)
        return "failed"
    except (CoreUnavailable, BotoCoreError):
        raise  # an outage: the task tries again later (tasks.py)
    except Exception:
        # A bug or an outage: details only in the log, a plain message for the client
        logger.exception("Unexpected error while ingesting source %s", source_id)
        core.update_status(source_id, version, "failed", status_detail=GENERIC_FAILURE)
        raise

    # Status stays "ingesting": B16 chunks the raw pages and then reports "ready".
    logger.info("Saved %s for source %s v%s", saved, source_id, version)
    return "raw_pages_saved" if source["type"] == "url" else "text_extracted"


def report_failure(core: CoreClient, source_id: uuid.UUID, version: int) -> None:
    """Last attempt failed because of an outage: tell core, if core can be reached at all."""
    try:
        core.update_status(source_id, version, "failed", status_detail=GENERIC_FAILURE)
    except Exception:
        logger.exception("Could not report the failure of source %s to core", source_id)


def delete_source(
    tenant_id: uuid.UUID, source_id: uuid.UUID, *, core: CoreClient, storage: RawStorage
) -> str:
    """ingestion.delete_source: raw files (B14) and chunks (B16), then the row in core."""
    deleted = storage.delete_source(tenant_id, source_id)
    logger.info("Deleted %s raw file(s) of source %s", deleted, source_id)
    if not core.delete_source(source_id):
        logger.warning("core refused to delete source %s (not in status deleting)", source_id)
        return "core_refused"
    return "deleted"


def delete_tenant_storage(tenant_id: uuid.UUID, *, storage: RawStorage) -> str:
    """ingestion.delete_tenant_storage: raw files (B14); the chunks partition comes in B16."""
    deleted = storage.delete_tenant(tenant_id)
    logger.info("Deleted %s raw file(s) of the tenant", deleted)
    return "deleted"
