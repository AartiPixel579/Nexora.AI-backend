"""Tests for platform_common.errors: every error has the contract's format."""

import json
import logging

import pytest
from django.test import RequestFactory

from platform_common.errors import ERROR_CODES, server_error
from platform_common.request_id import reset_current_request_id
from platform_common.tenancy.context import reset_current_tenant

pytestmark = pytest.mark.urls("tests.error_urls")


@pytest.fixture(autouse=True)
def clean_context():
    reset_current_tenant()
    reset_current_request_id()
    yield
    reset_current_tenant()
    reset_current_request_id()


def assert_error(response, status_code, code):
    """Checks the status, the exact shape and returns the inner "error" object."""
    assert response.status_code == status_code
    assert response["Content-Type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert error["code"] == code
    assert error["code"] in ERROR_CODES
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["details"], dict)
    # Same request ID as the response header, so support can find the log lines
    assert error["request_id"] == response["X-Request-ID"]
    return error


def test_validation_error_lists_the_fields(client):
    response = client.post("/validate/", {"name": "far too long"}, content_type="application/json")

    error = assert_error(response, 400, "validation_error")
    assert error["message"] == "Invalid input."
    assert list(error["details"]) == ["name"]
    assert isinstance(error["details"]["name"], list)


def test_missing_field_is_a_validation_error(client):
    response = client.post("/validate/", {}, content_type="application/json")

    assert assert_error(response, 400, "validation_error")["details"]["name"]


def test_error_not_tied_to_a_field_goes_to_non_field_errors(client):
    error = assert_error(client.get("/raise/list-error/"), 400, "validation_error")

    assert error["details"] == {"non_field_errors": ["Pick a file or a URL."]}


def test_broken_json_is_a_validation_error(client):
    response = client.post("/validate/", "{not json", content_type="application/json")

    assert_error(response, 400, "validation_error")


def test_not_logged_in_is_401_even_without_a_login_method(client):
    # Without a login method DRF would answer 403; the contract says 401
    assert_error(client.get("/raise/not-logged-in/"), 401, "not_authenticated")


def test_permission_denied(client):
    assert_error(client.get("/raise/forbidden/"), 403, "permission_denied")


def test_not_found(client):
    assert_error(client.get("/raise/missing/"), 404, "not_found")


def test_django_http404_becomes_not_found_without_its_text(client):
    error = assert_error(client.get("/raise/django-404/"), 404, "not_found")

    assert "secret" not in error["message"]


def test_wrong_method(client):
    assert_error(client.delete("/validate/"), 405, "method_not_allowed")


def test_unsupported_media_type(client):
    response = client.post("/validate/", "name=x", content_type="text/plain")

    assert_error(response, 415, "unsupported_media_type")


def test_conflict_keeps_its_message(client):
    error = assert_error(client.get("/raise/conflict/"), 409, "conflict")

    assert error["message"] == "Only pending sources can be approved."


def test_personal_data_detected_keeps_its_details(client):
    error = assert_error(client.get("/raise/personal-data/"), 422, "personal_data_detected")

    assert error["details"] == {"fields": ["answer"]}


def test_quota_exceeded(client):
    assert_error(client.get("/raise/quota/"), 429, "quota_exceeded")


def test_throttled_is_rate_limited_with_retry_after(client):
    response = client.get("/throttled/")

    assert_error(response, 429, "rate_limited")
    assert response["Retry-After"] == "8"


def test_unexpected_error_hides_details_and_is_logged(client, caplog):
    caplog.set_level(logging.ERROR, logger="platform_common.errors")

    response = client.get("/raise/bug/")

    error = assert_error(response, 500, "internal_error")
    assert "hunter2" not in response.content.decode()
    assert error["details"] == {}
    assert any("RaiseView" in record.getMessage() for record in caplog.records)


def test_unknown_url_gets_the_same_format(client):
    assert_error(client.get("/no-such-page/"), 404, "not_found")


def test_server_error_page():
    request = RequestFactory().get("/anything/")
    request.request_id = "req-123"

    response = server_error(request)

    assert response.status_code == 500
    error = json.loads(response.content)["error"]
    assert error["code"] == "internal_error"
    assert error["details"] == {}
    assert error["request_id"] == "req-123"
