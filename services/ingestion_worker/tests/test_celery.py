"""The task names are the contract (docs/contracts/celery-tasks.md)."""

from config import celery_app

CONTRACT_TASKS = {
    "ingestion.ingest_source",
    "ingestion.delete_source",
    "ingestion.purge_source",
    "ingestion.delete_tenant_storage",
}


def test_all_contract_tasks_are_registered():
    celery_app.loader.import_default_modules()

    assert CONTRACT_TASKS <= set(celery_app.tasks)


def test_tasks_take_keyword_arguments_as_in_the_contract():
    tasks = celery_app.tasks

    assert tasks["ingestion.ingest_source"].__wrapped__.__code__.co_varnames[1:4] == (
        "tenant_id",
        "source_id",
        "version",
    )
    assert tasks["ingestion.delete_source"].__wrapped__.__code__.co_varnames[1:3] == (
        "tenant_id",
        "source_id",
    )
    assert tasks["ingestion.purge_source"].__wrapped__.__code__.co_varnames[1:3] == (
        "tenant_id",
        "source_id",
    )
    assert tasks["ingestion.delete_tenant_storage"].__wrapped__.__code__.co_varnames[1:2] == (
        "tenant_id",
    )


def test_the_worker_reads_every_ingestion_queue():
    """celery-tasks.md: first uploads go to ingestion-priority, everything else to ingestion,
    the rich pass to ingestion-rich. A queue no worker reads leaves its jobs waiting forever."""
    from pathlib import Path

    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    command = next(line for line in dockerfile.splitlines() if line.startswith("CMD "))
    queues = command.split('"-Q", "')[1].split('"')[0].split(",")
    assert queues == ["ingestion-priority", "ingestion", "ingestion-rich"]


def test_one_job_is_prefetched_at_a_time():
    from django.conf import settings

    assert settings.CELERY_WORKER_PREFETCH_MULTIPLIER == 1
