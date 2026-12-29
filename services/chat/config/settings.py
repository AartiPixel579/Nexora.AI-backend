"""Django settings for a Nexora.AI service (B03 template).

Every value that can differ between laptops, CI and production comes from
environment variables (.env + docker-compose.yml). Nothing secret is written here.
The code is identical in every service: SERVICE_NAME, DB_SCHEMA and PORT tell
the services apart.
"""

import os
import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------
# Helpers: read environment variables, fail with a clear message if missing
# ---------------------------------------------------------------------
def env(name: str, default: str | None = None) -> str:
    """Return the variable's value; raise a clear error if it is missing or empty."""
    value = os.environ.get(name, default)
    if value is None or value.strip() == "":
        raise ImproperlyConfigured(f"Environment variable {name} must be set (see .env.example).")
    return value.strip()


def env_bool(name: str, default: str = "false") -> bool:
    """'true', '1', 'yes' or 'on' (any case) -> True; anything else -> False."""
    return env(name, default).lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    """Comma-separated value -> list, e.g. 'localhost,127.0.0.1'."""
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# ---------------------------------------------------------------------
# This service
# ---------------------------------------------------------------------
SERVICE_NAME = env("SERVICE_NAME")  # e.g. "core-service"
SERVICE_TOKEN_SECRET = env("SERVICE_TOKEN_SECRET")  # used by platform-common

SECRET_KEY = env("DJANGO_SECRET_KEY")
DEBUG = env_bool("DJANGO_DEBUG")
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS")

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "rest_framework",
    "drf_spectacular",  # OpenAPI schema + Swagger UI (B06)
    # Row-Level Security: every query runs with the current tenant set in Postgres (B09)
    "platform_common.tenancy",
    # Finding the chunks that answer a question (B20)
    "retrieval",
    # Conversations and answers (B21)
    "conversations",
]

MIDDLEWARE = [
    # platform-common: request ID + tenant context for every request (must be first)
    "platform_common.middleware.RequestContextMiddleware",
    # one log line per request, with the request ID
    "config.access_log.AccessLogMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "config.urls"

# Only needed for HTML pages; our only one is Swagger UI (drf-spectacular's template)
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {},
    }
]

# ---------------------------------------------------------------------
# Database: one shared Postgres, one schema per service (docs/decisions/0001)
# ---------------------------------------------------------------------
DB_SCHEMA = env("DB_SCHEMA")  # e.g. "core"
if not re.fullmatch(r"[a-z_][a-z0-9_]*", DB_SCHEMA):
    raise ImproperlyConfigured(f"DB_SCHEMA must be a simple lowercase name, got {DB_SCHEMA!r}.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": env("DB_HOST"),
        "PORT": env("DB_PORT", "5432"),
        "NAME": env("DB_NAME"),
        "USER": env("DB_USER"),  # nexora_app, never the postgres superuser
        "PASSWORD": env("APP_DB_PASSWORD"),
        # Tables go into this service's schema; pgvector lives in public
        "OPTIONS": {"options": f"-c search_path={DB_SCHEMA},public"},
        # 0 = a new connection per request: the safe choice under ASGI
        "CONN_MAX_AGE": 0,
        # Each request is one transaction, so the tenant set for Row-Level Security
        # (SET LOCAL app.tenant_id) holds for every query of the request (B09)
        "ATOMIC_REQUESTS": True,
        # Each service gets its own test database (e.g. test_nexora_core),
        # so tests of different services can run at the same time.
        "TEST": {"NAME": f"test_{env('DB_NAME')}_{DB_SCHEMA}"},
    },
    # Retrieval (B20; decisions 0004 and 0020): chat-service's READ-ONLY role. It may only
    # SELECT ingestion.chunks and core.knowledge_active_versions; Row-Level Security applies
    # (role created by docker/postgres/init/02-chat-role.sh). Queries name the schemas.
    "knowledge": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": env("DB_HOST"),
        "PORT": env("DB_PORT", "5432"),
        "NAME": env("DB_NAME"),
        "USER": os.environ.get("CHAT_DB_USER", "").strip() or "nexora_chat_reader",
        "PASSWORD": os.environ.get("CHAT_DB_PASSWORD", ""),
        "OPTIONS": {"options": "-c search_path=public"},  # pgvector's type lives in public
        "CONN_MAX_AGE": 0,
        # Retrieval opens its own transaction per search (tenant_transaction)
        "ATOMIC_REQUESTS": False,
        # Tests: the same test database as "default", still as the read-only role (tests
        # create look-alikes of the chunks table and the view there: tests/conftest.py)
        "TEST": {"MIRROR": "default"},
    },
}

# Chat (B21): core-service's internal endpoints (API keys, settings, usage), the answer
# model (decision 0022 is pending; gemini-3.8-flash passed the 49/49 language test)
CORE_SERVICE_URL = env("CORE_SERVICE_URL", "http://core:8001").rstrip("/")
CORE_TIMEOUT_SECONDS = float(env("CORE_TIMEOUT_SECONDS", "5"))
# Answer models, tried in this order: when one is busy or fails, the next one answers, so a
# visitor almost never sees "can't answer right now". GEMINI_ANSWER_MODELS (comma list)
# replaces the whole list; GEMINI_ANSWER_MODEL (one model) only changes the first one.
DEFAULT_ANSWER_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.5-flash",
)


def answer_models(models: str, first: str) -> list[str]:
    """The answer models in order, without empty names or repeats."""
    chosen = [name.strip() for name in models.split(",")] if models.strip() else []
    if not chosen:
        chosen = [first.strip(), *DEFAULT_ANSWER_MODELS] if first.strip() else []
    chosen = chosen or list(DEFAULT_ANSWER_MODELS)
    return list(dict.fromkeys(name for name in chosen if name))


# Both are optional (empty = the defaults above), so they are read directly
GEMINI_ANSWER_MODELS = answer_models(
    os.environ.get("GEMINI_ANSWER_MODELS", ""), os.environ.get("GEMINI_ANSWER_MODEL", "")
)
GEMINI_ANSWER_MODEL = GEMINI_ANSWER_MODELS[0]
# Seconds one model may take; after ANSWER_TOTAL_SECONDS in all, no further model is tried
# and the visitor gets the apology (so 5 slow models never mean a 100-second wait)
ANSWER_TIMEOUT_SECONDS = float(env("ANSWER_TIMEOUT_SECONDS", "20"))
ANSWER_TOTAL_SECONDS = float(env("ANSWER_TOTAL_SECONDS", "45"))
# The languages recognised in visitors' messages (decision 0030 update 2026-12-29), ISO
# 639-1 codes. Replies follow them; to support a new language, add its code here.
CHAT_DETECT_LANGUAGES = env_list(
    "CHAT_DETECT_LANGUAGES",
    "en,hi,es,fr,de,pt,it,nl,sv,pl,tr,ru,ar,ur,bn,mr,gu,pa,ta,te,ja,zh,ko,vi,th,id",
)
CONVERSATION_TOKEN_HOURS = int(env("CONVERSATION_TOKEN_HOURS", "24"))
# Dashboard logins (decision 0023): the same JWT_SECRET_KEY as core-service, so chat can
# check the access token itself (chat history for owners and agents). Read directly: chat
# still starts without it; only the dashboard history then answers 500 (see the log).
JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", "").strip()

# Retrieval (B20; decision 0020)
RETRIEVAL_TOP_K = int(env("RETRIEVAL_TOP_K", "6"))  # chunks handed to the answer model
RETRIEVAL_CANDIDATES = int(env("RETRIEVAL_CANDIDATES", "30"))  # per search, before merging
# Below this cosine similarity (and without a matching number/code) nothing counts as
# relevant: the chatbot says it does not know. Tuned with tests/test_retrieval_quality.py
RETRIEVAL_MIN_SIMILARITY = float(env("RETRIEVAL_MIN_SIMILARITY", "0.6"))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------
# Django REST Framework: secure by default
# No login method yet (B10 adds user JWTs, B11 API keys), so every DRF
# endpoint is closed until a task opens it on purpose.
# ---------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    # Every error in the contract's format: {"error": {code, message, details, request_id}}
    "EXCEPTION_HANDLER": "platform_common.errors.exception_handler",
    # drf-spectacular builds the OpenAPI schema from the code
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# ---------------------------------------------------------------------
# API docs (B06): Swagger UI at /v1/docs/, schema at /v1/schema/.
# The contract in docs/openapi/ is the source of truth; tests/test_contract.py
# checks that every endpoint in the code exists there.
# Off unless API_DOCS_ENABLED=true (true in .env.example for laptops;
# leave it off in production so the internal endpoints are not advertised).
# ---------------------------------------------------------------------
API_DOCS_ENABLED = env_bool("API_DOCS_ENABLED")

SPECTACULAR_SETTINGS = {
    "TITLE": f"Nexora.AI {SERVICE_NAME} API",
    "DESCRIPTION": "Generated from the code. The contract is docs/openapi/ in the repo.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,  # the schema endpoint itself is not an API endpoint
    # The docs pages need no login (they are switched off where that matters)
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
}

# ---------------------------------------------------------------------
# Time and language
# ---------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------
# Logging: every line shows request_id and tenant_id (platform-common)
# ---------------------------------------------------------------------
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
    # Django's own messages use our format too (and are not printed twice)
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
