"""Django settings for a Nexora.AI service (B03 template).

Every value that can differ between laptops, CI and production comes from
environment variables (.env + docker-compose.yml). Nothing secret is written here.
The code is identical in every service: SERVICE_NAME, DB_SCHEMA and PORT tell
the services apart.
"""

import os
import re
from datetime import timedelta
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
    # core-service apps
    "tenants",  # client companies (B09)
    "accounts",  # users, roles, login directory (B09)
    "roles",  # roles and permissions decided by the owner (decision 0033)
    "knowledge",  # knowledge sources: websites and documents (B13)
    "api_keys",  # secret and publishable keys for client companies (B11)
    "tenant_settings",  # settings, branding and their versions (B12)
    "tickets",  # tickets for human handoff, with their history (B22)
    "knowledge_candidates",  # agent answers offered as knowledge (B25)
    "query_types",  # query types and their specialists, for handoff routing (decision 0035)
    "audit",  # audit log: who did what and when (B29)
    "usage",  # usage analytics and plan limits (B31)
    "notifications",  # the dashboard's notification bell (decision 0028)
]

MIDDLEWARE = [
    # platform-common: request ID + tenant context for every request (must be first)
    "platform_common.middleware.RequestContextMiddleware",
    # audit log: saves refused attempts (wrong password, 403) after the response (B29)
    "audit.middleware.AuditMiddleware",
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

# Audit log (B29): how many proxies of ours stand in front of core (the dashboard's
# Next.js server = 1). The caller's IP is read that many entries from the END of
# X-Forwarded-For; 0 = use the direct peer and ignore the header (it could be faked).
TRUSTED_PROXY_HOPS = int(env("TRUSTED_PROXY_HOPS", "0"))


# chat-service's read-only database role (decision 0004): core's migration lets it read the
# view knowledge_active_versions, if the role exists (docker/postgres/init/02-chat-role.sh)
CHAT_DB_USER = env("CHAT_DB_USER", "nexora_chat_reader")
if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", CHAT_DB_USER):
    raise ImproperlyConfigured(
        f"CHAT_DB_USER must be a simple lowercase name, got {CHAT_DB_USER!r}."
    )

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
    }
}

# Users are our own model (B09): roles, no Django groups/permissions/admin
AUTH_USER_MODEL = "accounts.User"

# ---------------------------------------------------------------------
# Login (B10): JWT access + refresh tokens, signed with their own secret
# ---------------------------------------------------------------------
JWT_SECRET_KEY = env("JWT_SECRET_KEY")
if len(JWT_SECRET_KEY) < 32:
    raise ImproperlyConfigured("JWT_SECRET_KEY must be at least 32 characters long.")
ACCESS_TOKEN_LIFETIME = timedelta(minutes=15)
REFRESH_TOKEN_LIFETIME = timedelta(days=7)

# Password rules (B10, decision 0029): at least 8 characters, not too common, not only digits,
# not too similar to the user's email or name, and an uppercase letter, a lowercase letter,
# a number and a symbol
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "accounts.password_rules.CharacterMixValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
        "OPTIONS": {"user_attributes": ("email", "name")},
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Cache (B12): Redis db 1 (db 0 is Celery). Used for tenant settings that other
# services fetch often; every change clears the tenant's entry.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": env("REDIS_CACHE_URL"),
        "KEY_PREFIX": "core",
        "TIMEOUT": 300,
    }
}

# ---------------------------------------------------------------------
# Celery (B13): core-service only SENDS jobs; the ingestion worker runs them.
# Contract: docs/contracts/celery-tasks.md
# ---------------------------------------------------------------------
CELERY_BROKER_URL = env("CELERY_BROKER_URL")
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_BROKER_CONNECTION_TIMEOUT = 5  # seconds; a request must not hang if Redis is down
CELERY_TASK_PUBLISH_RETRY_POLICY = {
    "max_retries": 3,
    "interval_start": 0,
    "interval_step": 0.5,
    "interval_max": 1,
}

# ---------------------------------------------------------------------
# File storage (B13): SeaweedFS locally, Amazon S3 in production (decision 0001)
# Two endpoints, because a pre-signed URL only works with the host it was signed for:
#   S3_ENDPOINT_URL        -> this service and the worker (inside Docker)
#   S3_PUBLIC_ENDPOINT_URL -> upload links for Postman / the browser
# Empty = Amazon S3 (boto3 then picks the AWS address itself).
# ---------------------------------------------------------------------
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "").strip() or None
S3_PUBLIC_ENDPOINT_URL = os.environ.get("S3_PUBLIC_ENDPOINT_URL", "").strip() or S3_ENDPOINT_URL
S3_ACCESS_KEY_ID = env("S3_ACCESS_KEY_ID")
S3_SECRET_ACCESS_KEY = env("S3_SECRET_ACCESS_KEY")
S3_BUCKET = env("S3_BUCKET")
S3_REGION = env("S3_REGION")

# Knowledge source uploads (B13)
KNOWLEDGE_MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB per file
# Pictures go to the AI reader in one piece (decision 0041): 10 MB
KNOWLEDGE_MAX_IMAGE_BYTES = 10 * 1024 * 1024
KNOWLEDGE_UPLOAD_URL_SECONDS = 15 * 60  # the upload link works for 15 minutes
KNOWLEDGE_DOWNLOAD_URL_SECONDS = 15 * 60  # the worker's download link, the same
KNOWLEDGE_IMAGE_URL_SECONDS = 60 * 60  # a picture shown in the chat (decision 0041)
KNOWLEDGE_PREVIEW_URL_SECONDS = 5 * 60  # "Preview" in the dashboard: opens the file once

# Our own chat page (the widget app: the hosted chat link and the website bubble run there).
# Every publishable key accepts these host names on top of the company's allowed websites, so
# a company lists only ITS websites. Where the bubble may appear stays limited to them: the
# chat page tells the browser so (frame-ancestors, from allowed_domains in /v1/widget/config).
# Comma list of host names, e.g. "localhost" or "nexora-widget.vercel.app". Empty = none.
CHAT_PAGE_HOSTS = [
    host.strip().lower().rstrip(".")
    for host in os.environ.get("CHAT_PAGE_HOSTS", "").split(",")
    if host.strip()
]

# Deleted knowledge can be restored for this many days, then a daily job removes it for good
# (decision 0034; python manage.py remove_deleted_sources). The bell reminds 3 days before.
KNOWLEDGE_RESTORE_DAYS = int(env("KNOWLEDGE_RESTORE_DAYS", "30"))
KNOWLEDGE_REMOVAL_REMINDER_DAYS = 3
if not 1 <= KNOWLEDGE_RESTORE_DAYS <= 365:
    raise ImproperlyConfigured("KNOWLEDGE_RESTORE_DAYS must be between 1 and 365.")

# Unfinished features hidden everywhere, e.g. on the demo (decision 0031). Comma list of:
# forms, learned_answers, human_handoff, agent_role, viewer_role. Empty = everything shown.
FEATURE_NAMES = ("forms", "learned_answers", "human_handoff", "agent_role", "viewer_role")
HIDDEN_FEATURES = sorted(
    {name.strip().lower() for name in os.environ.get("HIDDEN_FEATURES", "").split(",")} - {""}
)
if unknown := set(HIDDEN_FEATURES) - set(FEATURE_NAMES):
    raise ImproperlyConfigured(
        f"HIDDEN_FEATURES: unknown {', '.join(sorted(unknown))}; use {', '.join(FEATURE_NAMES)}."
    )

# Plans and their limits per calendar month, UTC (B31; decision 0021). None = unlimited.
# Only "messages" is enforced for now; AI tokens are counted, never blocked. Change the
# numbers here; a company's plan is set with: python manage.py set_plan <tenant_id> <plan>
# website_file_pages: pages read from each PDF/DOCX found on a client's website (decision
# 0025; proposed numbers - the manager sets the final ones here; max 500)
USAGE_PLANS = {
    "free": {"messages": 500, "website_file_pages": 20},
    "starter": {"messages": 5_000, "website_file_pages": 100},
    "pro": {"messages": 50_000, "website_file_pages": 300},
    "enterprise": {"messages": None, "website_file_pages": 500},
}


# Tickets (B22): where agent replies are delivered (chat-service's internal endpoint).
# TICKET_REPLY_DELIVERY=log only writes a log line instead (laptops, until chat-service
# has the endpoint, B19). Decision: docs/decisions/0012-tickets.md
CHAT_SERVICE_URL = env("CHAT_SERVICE_URL", "http://chat:8002")
TICKET_REPLY_DELIVERY = env("TICKET_REPLY_DELIVERY", "chat-service")
if TICKET_REPLY_DELIVERY not in {"chat-service", "log"}:
    raise ImproperlyConfigured("TICKET_REPLY_DELIVERY must be 'chat-service' or 'log'.")

# ---------------------------------------------------------------------
# Django REST Framework: secure by default
# Every DRF endpoint needs a login unless a view opens it on purpose.
# ---------------------------------------------------------------------
REST_FRAMEWORK = {
    # Dashboard users log in with JWT (B10); API keys follow in B11.
    # Internal endpoints (/internal/...) set their own: service tokens only.
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.authentication.JWTAuthentication"],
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
    # ...and ignore a login token sent to them (they run without a database transaction)
    "SERVE_AUTHENTICATION": [],
    # Names for choice lists that appear more than once (B13), as in the contract
    "ENUM_NAME_OVERRIDES": {
        "KnowledgeSourceType": "knowledge.models.KnowledgeSource.Type",
        "KnowledgeSourceStatus": "knowledge.models.KnowledgeSource.Status",
        "CreateKnowledgeSourceType": "knowledge.models.KnowledgeSource.USER_TYPES",
        "SourceStatusUpdateStatus": "knowledge.models.KnowledgeSource.WORKER_STATUSES",
        "ApiKeyType": "api_keys.models.ApiKey.Type",  # B11
    },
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
        # Presidio (privacy layers) logs the text it analyses at DEBUG, i.e. raw personal
        # data: never below WARNING, whatever LOG_LEVEL says (found by B33)
        "presidio-analyzer": {"level": "WARNING"},
    },
}


# ---------------------------------------------------------------------
# Email (decision 0029: forgot-password links)
# With EMAIL_HOST empty (local development, tests) emails are only printed in the logs.
# For Gmail: EMAIL_HOST=smtp.gmail.com, EMAIL_PORT=587, EMAIL_HOST_USER = the Gmail address,
# EMAIL_HOST_PASSWORD = a Google "app password" (never the normal password).
# ---------------------------------------------------------------------
EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()
EMAIL_BACKEND = (
    "django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend"
)
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587") or "587")
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "").strip()
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "").strip()
EMAIL_USE_TLS = True
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = (
    os.environ.get("DEFAULT_FROM_EMAIL", "").strip() or "Nexora.AI <no-reply@localhost>"
)
# The dashboard's address, for the link in the email (no trailing slash)
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://localhost:3000").strip().rstrip("/")
# A reset link works once and for 1 hour (Django's password reset tokens)
PASSWORD_RESET_TIMEOUT = 60 * 60
# Forgot password: at most this many emails per address and per IP address per hour
FORGOT_PASSWORD_PER_EMAIL_PER_HOUR = 3
FORGOT_PASSWORD_PER_IP_PER_HOUR = 10
