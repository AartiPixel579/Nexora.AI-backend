"""Settings of the ingestion worker (B14 - Kiran).

Built from the service template (B03), but this service has no web server:
it runs Celery and takes jobs from Redis (queue "ingestion").
Every value comes from environment variables (.env + docker-compose.yml).
Contracts: docs/contracts/celery-tasks.md, docs/openapi/core.yaml (internal endpoints).
"""

import os
import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name: str, default: str | None = None) -> str:
    """Return the variable's value; raise a clear error if it is missing or empty."""
    value = os.environ.get(name, default)
    if value is None or value.strip() == "":
        raise ImproperlyConfigured(f"Environment variable {name} must be set (see .env.example).")
    return value.strip()


def env_bool(name: str, default: str = "false") -> bool:
    return env(name, default).lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: str) -> int:
    try:
        value = int(env(name, default))
    except ValueError as exc:
        raise ImproperlyConfigured(f"Environment variable {name} must be a whole number.") from exc
    if value < 1:
        raise ImproperlyConfigured(f"Environment variable {name} must be at least 1.")
    return value


# ---------------------------------------------------------------------
# This service
# ---------------------------------------------------------------------
SERVICE_NAME = env("SERVICE_NAME")  # "ingestion-worker"
SERVICE_TOKEN_SECRET = env("SERVICE_TOKEN_SECRET")  # used by platform-common
SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env_bool("DJANGO_DEBUG")

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    # Tenant guard (B09): every query runs with the current tenant set in Postgres, so
    # Row-Level Security on the chunks applies (B16, decision 0004)
    "platform_common.tenancy",
    "ingestion",
]

# ---------------------------------------------------------------------
# Database: schema "ingestion" (used from B16 on, for the chunks)
# ---------------------------------------------------------------------
DB_SCHEMA = env("DB_SCHEMA")  # "ingestion"
if not re.fullmatch(r"[a-z_][a-z0-9_]*", DB_SCHEMA):
    raise ImproperlyConfigured(f"DB_SCHEMA must be a simple lowercase name, got {DB_SCHEMA!r}.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": env("DB_HOST"),
        "PORT": env("DB_PORT", "5432"),
        "NAME": env("DB_NAME"),
        "USER": env("DB_USER"),
        "PASSWORD": env("APP_DB_PASSWORD"),
        "OPTIONS": {"options": f"-c search_path={DB_SCHEMA},public"},
        "CONN_MAX_AGE": 0,
        "TEST": {"NAME": f"test_{env('DB_NAME')}_{DB_SCHEMA}"},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
# Read-only role of chat-service (B20): gets SELECT on the chunks table and on core's
# knowledge_active_versions view (decision 0004)
CHAT_DB_USER = env("CHAT_DB_USER", "nexora_chat_reader")

# ---------------------------------------------------------------------
# Celery: Redis db 0 is the job queue (docs/contracts/celery-tasks.md)
# ---------------------------------------------------------------------
CELERY_BROKER_URL = env("CELERY_BROKER_URL")
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_DEFAULT_QUEUE = "ingestion"
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]  # never pickle: a job must not be able to run code
CELERY_TASK_IGNORE_RESULT = True  # results are reported to core-service, not stored
CELERY_RESULT_BACKEND = None
# A job is removed from Redis only after it finished, so a job that was running when
# the worker crashed or restarted runs again (our tasks are safe to run twice).
CELERY_TASK_ACKS_LATE = True
# Take one job at a time from Redis: a busy worker does not hold back other jobs (for
# example a first upload on "ingestion-priority") that another worker could start
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1  # take one job at a time: crawls are long
CELERY_TASK_SOFT_TIME_LIMIT = 14 * 60  # seconds; the task can still report "failed"
CELERY_TASK_TIME_LIMIT = 15 * 60  # hard stop
CELERY_WORKER_HIJACK_ROOT_LOGGER = False  # keep our log format (LOGGING below)

# ---------------------------------------------------------------------
# core-service (internal endpoints, service token from platform-common)
# ---------------------------------------------------------------------
CORE_SERVICE_URL = env("CORE_SERVICE_URL").rstrip("/")  # e.g. http://core:8001
CORE_SERVICE_NAME = "core-service"
CORE_TIMEOUT_SECONDS = 10

# ---------------------------------------------------------------------
# File storage: SeaweedFS locally, Amazon S3 in production (decision 0001)
# ---------------------------------------------------------------------
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "").strip() or None  # None = Amazon S3
S3_ACCESS_KEY_ID = env("S3_ACCESS_KEY_ID")
S3_SECRET_ACCESS_KEY = env("S3_SECRET_ACCESS_KEY")
S3_BUCKET = env("S3_BUCKET")
S3_REGION = env("S3_REGION")

# ---------------------------------------------------------------------
# Crawling. Pages and depth come per client from core (TenantSettings.crawl);
# these limits are the same for every client.
# ---------------------------------------------------------------------
CRAWL_USER_AGENT = env("CRAWL_USER_AGENT", "NexoraBot/1.0")
CRAWL_MAX_PAGE_BYTES = env_int("CRAWL_MAX_PAGE_BYTES", "5242880")  # 5 MB
# PDF and DOCX files of a website (decision 0025); pages read per file come from the plan
CRAWL_MAX_FILE_BYTES = env_int("CRAWL_MAX_FILE_BYTES", "20971520")  # 20 MB
CRAWL_PAGE_TIMEOUT_SECONDS = env_int("CRAWL_PAGE_TIMEOUT_SECONDS", "20")
CRAWL_MAX_SECONDS = env_int("CRAWL_MAX_SECONDS", "600")  # 10 minutes per crawl
CRAWL_REQUEST_DELAY_SECONDS = float(env("CRAWL_REQUEST_DELAY_SECONDS", "1"))  # per website
# Read pages built by JavaScript with headless Chromium (scrapy-playwright).
# Turn off only where no browser is installed.
CRAWL_JS_ENABLED = env_bool("CRAWL_JS_ENABLED", "true")

# ---------------------------------------------------------------------
# Document extraction, PDF and DOCX (B15, decisions 0007 and 0015)
# Strategy: hybrid (fast engine for simple pages, rich engine for tables, columns and
# scanned pages), fast or rich. DOCX always goes to the DOCX engine.
# Engines: pymupdf, pypdfium2, docling, gemini (see ingestion/extraction/engines.py).
# ---------------------------------------------------------------------
EXTRACTION_STRATEGY = env("EXTRACTION_STRATEGY", "hybrid")
EXTRACTION_FAST_ENGINE = env("EXTRACTION_FAST_ENGINE", "pymupdf")
EXTRACTION_RICH_ENGINE = env("EXTRACTION_RICH_ENGINE", "docling")
EXTRACTION_DOCX_ENGINE = env("EXTRACTION_DOCX_ENGINE", "docling")
# Hybrid: also send pages in Indic, Arabic, Hebrew, Thai... scripts to the rich engine.
# true with Gemini (B15 evaluation: PyMuPDF got 49% word errors on Hindi text pages).
EXTRACTION_COMPLEX_SCRIPTS_TO_RICH = env_bool("EXTRACTION_COMPLEX_SCRIPTS_TO_RICH", "false")
# rich_first ("Gemini first"): OCR for scanned pages Gemini could not read. none = they wait
# for the next try; docling needs ~3 GB of memory per worker.
EXTRACTION_FALLBACK_OCR = env("EXTRACTION_FALLBACK_OCR", "none")
EXTRACTION_OCR_LANGUAGES = [
    code.strip() for code in env("EXTRACTION_OCR_LANGUAGES", "en,hi").split(",") if code.strip()
]
EXTRACTION_MAX_FILE_BYTES = env_int("EXTRACTION_MAX_FILE_BYTES", "26214400")  # 25 MB, as core
EXTRACTION_MAX_PAGES = env_int("EXTRACTION_MAX_PAGES", "500")
EXTRACTION_MAX_SECONDS = env_int("EXTRACTION_MAX_SECONDS", "600")  # 10 minutes per file
# Docling's models, downloaded when the image is built (empty = Docling's own cache)
DOCLING_ARTIFACTS_PATH = os.environ.get("DOCLING_ARTIFACTS_PATH", "").strip() or None

# Gemini (rich engine for difficult PDF pages). The key comes from the environment only:
# GEMINI_API_KEY (Gemini API; free tier = public test documents only), or Vertex AI with
# GEMINI_USE_VERTEX=true + GOOGLE_CLOUD_PROJECT + GOOGLE_CLOUD_LOCATION (production).
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-3.1-flash-lite")
GEMINI_PAGES_PER_CALL = env_int("GEMINI_PAGES_PER_CALL", "5")
GEMINI_TIMEOUT_SECONDS = env_int("GEMINI_TIMEOUT_SECONDS", "180")  # per call
# Free tier: a few requests per minute. 7 seconds keeps a run under ~9 calls per minute;
# if the log shows many "Gemini answered 429" retries, use 15.
GEMINI_MIN_SECONDS_BETWEEN_CALLS = float(env("GEMINI_MIN_SECONDS_BETWEEN_CALLS", "0"))
# Empty = the model's default (compare other values with the evaluation)
GEMINI_THINKING_LEVEL = os.environ.get("GEMINI_THINKING_LEVEL", "").strip()
GEMINI_TEMPERATURE = os.environ.get("GEMINI_TEMPERATURE", "").strip()

if EXTRACTION_STRATEGY not in {"hybrid", "fast", "rich", "rich_first"}:
    raise ImproperlyConfigured("EXTRACTION_STRATEGY must be hybrid, fast, rich or rich_first.")
if EXTRACTION_FALLBACK_OCR not in {"none", "docling"}:
    raise ImproperlyConfigured("EXTRACTION_FALLBACK_OCR must be none or docling.")
if EXTRACTION_RICH_ENGINE not in {"docling", "gemini"}:
    raise ImproperlyConfigured("EXTRACTION_RICH_ENGINE must be docling or gemini.")
if EXTRACTION_FAST_ENGINE not in {"pymupdf", "pypdfium2"}:
    raise ImproperlyConfigured("EXTRACTION_FAST_ENGINE must be pymupdf or pypdfium2.")
if EXTRACTION_DOCX_ENGINE != "docling":
    raise ImproperlyConfigured("EXTRACTION_DOCX_ENGINE must be docling (the only DOCX engine).")

# ---------------------------------------------------------------------
# Time and logging (same format as the web services)
# ---------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_context": {"()": "platform_common.log_context.RequestContextLogFilter"},
    },
    "formatters": {
        "standard": {
            "format": (
                "%(asctime)s %(levelname)s %(name)s "
                "service=" + SERVICE_NAME + " "
                "request_id=%(request_id)s tenant_id=%(tenant_id)s %(message)s"
            ),
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
            "filters": ["request_context"],
        },
    },
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO").upper()},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "celery": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
