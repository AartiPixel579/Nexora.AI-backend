"""Jobs for the ingestion worker (B13), exactly as in docs/contracts/celery-tasks.md.

- Sent by name, so core-service never imports the worker's code, always with the queue:
  "ingestion-priority" for a tenant's first uploads (no source of the tenant is ready or
  partially ready yet), otherwise "ingestion" (decision 0015), so a new client gets its
  first answers quickly even while other clients upload a lot.
- Sent only AFTER the database transaction is committed (transaction.on_commit), so the
  worker never sees a source that is not saved yet.
- If Redis cannot be reached at that moment, the error is logged (robust=True) and the
  request still succeeds: the source is saved, only the job is missing.
"""

import logging

from django.db import transaction

from config.celery import celery_app

logger = logging.getLogger("knowledge.jobs")

QUEUE = "ingestion"
PRIORITY_QUEUE = "ingestion-priority"
INGEST_SOURCE = "ingestion.ingest_source"
DELETE_SOURCE = "ingestion.delete_source"
PURGE_SOURCE = "ingestion.purge_source"


def _send(task_name: str, kwargs: dict, queue: str) -> None:
    celery_app.send_task(task_name, kwargs=kwargs, queue=queue)
    logger.info("Queued %s for source %s on %s", task_name, kwargs["source_id"], queue)


def _send_after_commit(task_name: str, kwargs: dict, queue: str = QUEUE) -> None:
    transaction.on_commit(lambda: _send(task_name, kwargs, queue), robust=True)


def ingestion_queue(source) -> str:
    """The priority queue until the tenant has something searchable (decision 0015)."""
    from knowledge.models import KnowledgeSource

    Status = KnowledgeSource.Status
    searchable = KnowledgeSource.objects.filter(
        tenant_id=source.tenant_id, status__in=[Status.READY, Status.PARTIALLY_READY]
    ).exists()
    return QUEUE if searchable else PRIORITY_QUEUE


def queue_ingestion(source) -> None:
    """ingestion.ingest_source {tenant_id, source_id, version} - after approve."""
    _send_after_commit(
        INGEST_SOURCE,
        {
            "tenant_id": str(source.tenant_id),
            "source_id": str(source.id),
            "version": source.version,
        },
        ingestion_queue(source),
    )


def queue_deletion(source) -> None:
    """ingestion.delete_source {tenant_id, source_id} - after delete: chunks go, the original
    stays for a restore (decision 0034)."""
    _send_after_commit(
        DELETE_SOURCE,
        {"tenant_id": str(source.tenant_id), "source_id": str(source.id)},
    )


def queue_purge(source) -> None:
    """ingestion.purge_source {tenant_id, source_id} - the restore time is over: the worker
    removes every file, then asks core to remove the row (decision 0034)."""
    _send_after_commit(
        PURGE_SOURCE,
        {"tenant_id": str(source.tenant_id), "source_id": str(source.id)},
    )
