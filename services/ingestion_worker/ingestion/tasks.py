"""The Celery tasks of the ingestion worker (B14 - Kiran).

Names and arguments are the contract in docs/contracts/celery-tasks.md: core-service
sends them by name, e.g.
    celery_app.send_task("ingestion.ingest_source",
                         kwargs={"tenant_id": ..., "source_id": ..., "version": 2},
                         queue="ingestion")
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager

from celery import shared_task
from celery.utils.time import get_exponential_backoff_interval

from ingestion import pipeline
from ingestion.core_client import CoreClient
from ingestion.storage import RawStorage
from platform_common.request_id import (
    is_valid_request_id,
    new_request_id,
    reset_current_request_id,
    set_current_request_id,
)
from platform_common.tenancy.context import tenant_context

# Outages (core-service, file storage, Gemini embeddings or the database not reachable) are
# retried with growing pauses:
# up to about 1, 2, 4, 8 and 16 minutes (random within that, so retries spread out).
RETRYABLE = pipeline.OUTAGES  # core, file storage, the embedding service or the database
# The rich pass also waits for the rich engine (Gemini) to answer again (decision 0015)
RICH_RETRYABLE = (*pipeline.OUTAGES, pipeline.RichUnavailable)
MAX_RETRIES = 5
RETRY_OPTIONS = {
    "bind": True,
    "autoretry_for": RETRYABLE,
    "retry_backoff": 60,
    "retry_backoff_max": 16 * 60,
    "retry_jitter": True,
    "max_retries": MAX_RETRIES,
}


def retry_delay(retries: int) -> int:
    return get_exponential_backoff_interval(
        factor=60, retries=retries, maximum=16 * 60, full_jitter=True
    )


@contextmanager
def job_context(task, tenant_id: str):
    """Tenant + request ID for the whole job, so every log line and core call carries them."""
    task_id = getattr(task.request, "id", None)
    token = set_current_request_id(task_id if is_valid_request_id(task_id) else new_request_id())
    try:
        with tenant_context(tenant_id):
            yield
    finally:
        reset_current_request_id(token)


@shared_task(name="ingestion.ingest_source", bind=True, max_retries=MAX_RETRIES)
def ingest_source(self, tenant_id: str, source_id: str, version: int) -> str:
    with job_context(self, tenant_id):
        core = CoreClient()
        try:
            return pipeline.ingest_source(
                uuid.UUID(tenant_id),
                uuid.UUID(source_id),
                int(version),
                core=core,
                storage=RawStorage(),
            )
        except RETRYABLE as exc:
            if self.request.retries >= self.max_retries:
                # Out of retries: the source must not stay "ingesting" forever
                pipeline.report_failure(core, uuid.UUID(source_id), int(version))
                raise
            raise self.retry(exc=exc, countdown=retry_delay(self.request.retries)) from exc


@shared_task(name="ingestion.rich_pages", bind=True, max_retries=MAX_RETRIES)
def rich_pages(self, tenant_id: str, source_id: str, version: int, pages: list[int]) -> str:
    """Pass 2 (queue ingestion-rich). After the last try, pages the rich engine could not
    read are given up (they keep their pass-1 text, or count as failed); an outage of core
    or the database after the last try leaves the version partially_ready for the check
    of stuck versions (B15 part 3, PR 4)."""
    with job_context(self, tenant_id):
        last_attempt = self.request.retries >= self.max_retries
        try:
            return pipeline.rich_pages(
                uuid.UUID(tenant_id),
                uuid.UUID(source_id),
                int(version),
                [int(n) for n in pages],
                core=CoreClient(),
                storage=RawStorage(),
                last_attempt=last_attempt,
            )
        except RICH_RETRYABLE as exc:
            if last_attempt:
                raise
            raise self.retry(exc=exc, countdown=retry_delay(self.request.retries)) from exc


@shared_task(name="ingestion.delete_source", **RETRY_OPTIONS)
def delete_source(self, tenant_id: str, source_id: str) -> str:
    with job_context(self, tenant_id):
        return pipeline.delete_source(
            uuid.UUID(tenant_id), uuid.UUID(source_id), core=CoreClient(), storage=RawStorage()
        )


@shared_task(name="ingestion.purge_source", **RETRY_OPTIONS)
def purge_source(self, tenant_id: str, source_id: str) -> str:
    """The restore time of a deleted source is over: remove it for good (decision 0034)."""
    with job_context(self, tenant_id):
        return pipeline.purge_source(
            uuid.UUID(tenant_id), uuid.UUID(source_id), core=CoreClient(), storage=RawStorage()
        )


@shared_task(name="ingestion.delete_tenant_storage", **RETRY_OPTIONS)
def delete_tenant_storage(self, tenant_id: str) -> str:
    with job_context(self, tenant_id):
        return pipeline.delete_tenant_storage(uuid.UUID(tenant_id), storage=RawStorage())
