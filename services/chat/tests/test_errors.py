"""The service answers errors in the contract's format (platform_common.errors)."""

from django.conf import settings


def test_drf_uses_the_platform_common_error_handler():
    handler = settings.REST_FRAMEWORK["EXCEPTION_HANDLER"]

    assert handler == "platform_common.errors.exception_handler"


def test_unknown_url_returns_the_json_error_format(client):
    response = client.get("/v1/does-not-exist/")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["details"] == {}
    assert error["request_id"] == response["X-Request-ID"]
