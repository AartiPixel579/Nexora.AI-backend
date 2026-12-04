"""/health/ and the request ID (B03 "Done when": /health returns OK)."""

import logging
import uuid

from django.conf import settings


def test_health_returns_ok_and_service_name(client):
    response = client.get("/health/")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": settings.SERVICE_NAME}


def test_health_sends_back_a_new_request_id(client):
    response = client.get("/health/")

    # platform-common's middleware is active: a fresh UUID is returned
    uuid.UUID(response["X-Request-ID"])


def test_health_keeps_a_safe_request_id_from_the_caller(client):
    response = client.get("/health/", headers={"X-Request-ID": "test-123"})

    assert response["X-Request-ID"] == "test-123"


def test_health_replaces_an_unsafe_request_id(client):
    response = client.get("/health/", headers={"X-Request-ID": "bad id\nfake log line"})

    assert response["X-Request-ID"] != "bad id\nfake log line"
    uuid.UUID(response["X-Request-ID"])


def test_health_only_allows_get(client):
    assert client.post("/health/").status_code == 405


def test_every_request_gets_one_access_log_line(client, caplog):
    caplog.set_level(logging.INFO, logger="nexora.access")

    client.get("/does-not-exist/")

    lines = [r.getMessage() for r in caplog.records if r.name == "nexora.access"]
    assert len(lines) == 1
    assert lines[0].startswith("GET /does-not-exist/ 404 ")


def test_health_checks_are_not_logged_at_info_level(client, caplog):
    caplog.set_level(logging.INFO, logger="nexora.access")

    client.get("/health/")

    assert not [r for r in caplog.records if r.name == "nexora.access"]
