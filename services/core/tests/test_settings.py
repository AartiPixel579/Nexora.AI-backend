"""Settings come from environment variables and use platform-common correctly."""

import logging
import runpy
from pathlib import Path

import pytest
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from config.settings import env, env_bool, env_list


def test_request_context_middleware_runs_first():
    assert settings.MIDDLEWARE[0] == "platform_common.middleware.RequestContextMiddleware"


def test_log_lines_get_request_id_and_tenant_id():
    handler = settings.LOGGING["handlers"]["console"]
    log_format = settings.LOGGING["formatters"]["standard"]["format"]

    assert "request_context" in handler["filters"]
    assert "request_id=%(request_id)s" in log_format
    assert "tenant_id=%(tenant_id)s" in log_format


def test_database_uses_this_services_schema_first():
    database = settings.DATABASES["default"]

    assert database["OPTIONS"]["options"] == f"-c search_path={settings.DB_SCHEMA},public"
    assert database["TEST"]["NAME"].endswith(f"_{settings.DB_SCHEMA}")


def test_every_request_is_one_database_transaction():
    # Needed for Row-Level Security: SET LOCAL app.tenant_id holds per transaction (B09)
    assert settings.DATABASES["default"]["ATOMIC_REQUESTS"] is True


def test_the_tenant_guard_is_installed():
    assert "platform_common.tenancy" in settings.INSTALLED_APPS


def test_service_never_connects_as_the_postgres_superuser():
    assert settings.DATABASES["default"]["USER"] != "postgres"


def test_service_token_secret_is_long_enough():
    assert len(settings.SERVICE_TOKEN_SECRET) >= 32


def test_drf_endpoints_are_closed_by_default():
    permissions = settings.REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"]

    assert permissions == ["rest_framework.permissions.IsAuthenticated"]


def test_missing_variable_gives_a_clear_error(monkeypatch):
    monkeypatch.delenv("NEXORA_TEST_MISSING", raising=False)

    with pytest.raises(ImproperlyConfigured, match="NEXORA_TEST_MISSING must be set"):
        env("NEXORA_TEST_MISSING")


def test_empty_variable_counts_as_missing(monkeypatch):
    monkeypatch.setenv("NEXORA_TEST_EMPTY", "   ")

    with pytest.raises(ImproperlyConfigured):
        env("NEXORA_TEST_EMPTY")


@pytest.mark.parametrize(
    "value, expected", [("true", True), ("1", True), ("YES", True), ("false", False), ("0", False)]
)
def test_env_bool(monkeypatch, value, expected):
    monkeypatch.setenv("NEXORA_TEST_BOOL", value)

    assert env_bool("NEXORA_TEST_BOOL") is expected


def test_env_list_splits_and_trims(monkeypatch):
    monkeypatch.setenv("NEXORA_TEST_LIST", " localhost, 127.0.0.1 ,,")

    assert env_list("NEXORA_TEST_LIST") == ["localhost", "127.0.0.1"]


def test_presidio_never_logs_the_text_it_checks(monkeypatch):
    # Presidio logs the analysed text at DEBUG (found by B33): its logger stays at WARNING,
    # even when someone sets LOG_LEVEL=DEBUG for core
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    loaded = runpy.run_path(str(Path(settings.BASE_DIR) / "config" / "settings.py"))

    assert loaded["LOGGING"]["root"]["level"] == "DEBUG"
    assert loaded["LOGGING"]["loggers"]["presidio-analyzer"]["level"] == "WARNING"
    assert logging.getLogger("presidio-analyzer").getEffectiveLevel() >= logging.WARNING
