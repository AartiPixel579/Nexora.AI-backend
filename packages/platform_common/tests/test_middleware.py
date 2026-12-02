"""Tests for platform_common.middleware.RequestContextMiddleware."""
import asyncio
import uuid

import pytest
from django.test import AsyncClient, Client, override_settings

from platform_common.request_id import (
    get_current_request_id,
    is_valid_request_id,
    reset_current_request_id,
)
from platform_common.tenancy.context import get_current_tenant, reset_current_tenant
from platform_common.tenancy.service_token import create_service_token

TENANT_A = uuid.UUID("11111111-1111-1111-1111-111111111111")


@pytest.fixture(autouse=True)
def clean_context():
    reset_current_tenant()
    reset_current_request_id()
    yield
    reset_current_tenant()
    reset_current_request_id()


def assert_context_is_clear():
    assert get_current_request_id() is None
    assert get_current_tenant() is None


def test_request_id_is_created_when_missing():
    response = Client().get("/echo/")
    request_id = response["X-Request-ID"]
    assert is_valid_request_id(request_id)
    body = response.json()
    assert body["request_id"] == request_id     # the view saw the same ID
    assert body["request_attr"] == request_id   # also available as request.request_id
    assert_context_is_clear()


def test_safe_request_id_from_caller_is_kept():
    response = Client().get("/echo/", HTTP_X_REQUEST_ID="caller-id-123")
    assert response["X-Request-ID"] == "caller-id-123"
    assert response.json()["request_id"] == "caller-id-123"


def test_unsafe_request_id_from_caller_is_replaced():
    response = Client().get("/echo/", HTTP_X_REQUEST_ID="bad id with spaces")
    assert response["X-Request-ID"] != "bad id with spaces"
    assert is_valid_request_id(response["X-Request-ID"])


def test_every_request_gets_its_own_id():
    client = Client()
    ids = {client.get("/echo/")["X-Request-ID"] for _ in range(5)}
    assert len(ids) == 5


def test_no_tenant_without_authentication():
    response = Client().get("/echo/")
    assert response.json()["tenant_id"] is None


def test_tenant_is_set_during_request_and_reset_after():
    with override_settings(SERVICE_NAME="chat-service"):
        token = create_service_token("core-service", tenant_id=TENANT_A)
    response = Client().get(
        "/internal/ping/", HTTP_X_SERVICE_TOKEN=token, HTTP_X_REQUEST_ID="req-abc"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == str(TENANT_A)   # set DURING the request
    assert body["request_id"] == "req-abc"
    assert response["X-Request-ID"] == "req-abc"
    assert_context_is_clear()                   # and reset AFTER it


def test_context_is_cleared_even_when_the_view_crashes():
    client = Client(raise_request_exception=False)
    response = client.get("/crash/")
    assert response.status_code == 500
    assert_context_is_clear()


def test_async_view_gets_request_id_and_context_is_cleared():
    async def call():
        return await AsyncClient().get("/echo-async/", headers={"X-Request-ID": "async-1"})

    response = asyncio.run(call())
    assert response["X-Request-ID"] == "async-1"
    assert response.json()["request_id"] == "async-1"
    assert_context_is_clear()