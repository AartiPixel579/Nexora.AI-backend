"""Jobs for the ingestion worker (B13), exactly as in docs/contracts/celery-tasks.md.

- Sent by name with queue="ingestion", so core-service never imports the worker's code.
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
INGEST_SOURCE = "ingestion.ingest_source"
DELETE_SOURCE = "ingestion.delete_source"


def _send(task_name: str, kwargs: dict) -> None:
    celery_app.send_task(task_name, kwargs=kwargs, queue=QUEUE)
    logger.info("Queued %s for source %s", task_name, kwargs["source_id"])


def _send_after_commit(task_name: str, kwargs: dict) -> None:
    transaction.on_commit(lambda: _send(task_name, kwargs), robust=True)


def queue_ingestion(source) -> None:
    """ingestion.ingest_source {tenant_id, source_id, version} - after approve."""
    _send_after_commit(
        INGEST_SOURCE,
        {
            "tenant_id": str(source.tenant_id),
            "source_id": str(source.id),
            "version": source.version,
        },
    )


def queue_deletion(source) -> None:
    """ingestion.delete_source {tenant_id, source_id} - after delete."""
    _send_after_commit(
        DELETE_SOURCE,
        {"tenant_id": str(source.tenant_id), "source_id": str(source.id)},
    )
