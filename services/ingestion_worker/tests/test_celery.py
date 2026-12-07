"""The task names are the contract (docs/contracts/celery-tasks.md)."""

from config import celery_app

CONTRACT_TASKS = {
    "ingestion.ingest_source",
    "ingestion.delete_source",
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
    assert tasks["ingestion.delete_tenant_storage"].__wrapped__.__code__.co_varnames[1:2] == (
        "tenant_id",
    )
