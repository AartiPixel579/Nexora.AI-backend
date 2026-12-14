"""The worker's settings: Celery as agreed in docs/contracts/celery-tasks.md."""

from django.conf import settings

from config import celery_app


def test_service_identity():
    assert settings.SERVICE_NAME == "ingestion-worker"
    assert settings.DB_SCHEMA == "ingestion"


def test_jobs_come_from_the_ingestion_queue_in_redis_db_0():
    assert celery_app.conf.task_default_queue == "ingestion"
    assert settings.CELERY_BROKER_URL.startswith("redis://")
    assert settings.CELERY_BROKER_URL.endswith("/0")


def test_only_json_jobs_are_accepted():
    # pickle would let a job run arbitrary code
    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.task_serializer == "json"


def test_a_job_is_not_lost_when_the_worker_stops():
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.worker_prefetch_multiplier == 1


def test_jobs_have_time_limits():
    assert celery_app.conf.task_soft_time_limit < celery_app.conf.task_time_limit
    assert celery_app.conf.task_time_limit <= 15 * 60


def test_crawl_limits_for_every_client():
    assert settings.CRAWL_MAX_PAGE_BYTES == 5 * 1024 * 1024
    assert settings.CRAWL_PAGE_TIMEOUT_SECONDS == 20
    assert settings.CRAWL_MAX_SECONDS == 600
    assert settings.CRAWL_USER_AGENT
    assert settings.CRAWL_REQUEST_DELAY_SECONDS == 1
    assert settings.CRAWL_JS_ENABLED is True


def test_core_service_url_has_no_trailing_slash():
    assert settings.CORE_SERVICE_URL.startswith("http")
    assert not settings.CORE_SERVICE_URL.endswith("/")


def test_extraction_settings():
    assert settings.EXTRACTION_STRATEGY == "hybrid"
    assert settings.EXTRACTION_FAST_ENGINE == "pymupdf"
    # The rich engine may be switched to Gemini in .env (B15 evaluation)
    assert settings.EXTRACTION_RICH_ENGINE in {"docling", "gemini"}
    assert settings.EXTRACTION_DOCX_ENGINE == "docling"
    assert settings.GEMINI_MODEL
    assert settings.GEMINI_PAGES_PER_CALL >= 1
    assert settings.EXTRACTION_OCR_LANGUAGES == ["en", "hi"]
    assert settings.EXTRACTION_MAX_FILE_BYTES == 25 * 1024 * 1024
    assert settings.EXTRACTION_MAX_PAGES == 500


def test_worker_takes_one_job_at_a_time():
    from pathlib import Path

    command = (Path(settings.BASE_DIR) / "Dockerfile").read_text()
    assert '"--concurrency", "1"' in command
