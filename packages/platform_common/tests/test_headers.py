"""Tests for platform_common.headers.internal_headers."""

import uuid

import pytest
from django.test import Client

from platform_common.headers import REQUEST_ID_HEADER, SERVICE_TOKEN_HEADER, internal_headers
from platform_common.request_id import reset_current_request_id, set_current_request_id
from platform_common.tenancy.context import reset_current_tenant, tenant_context
from platform_common.tenancy.service_token import verify_service_token

TENANT_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
TENANT_B = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture(autouse=True)
def clean_context():
    reset_current_tenant()
    reset_current_request_id()
    yield
    reset_current_tenant()
    reset_current_request_id()


def test_headers_carry_current_tenant_and_request_id():
    set_current_request_id("req-123")
    with tenant_context(TENANT_A):
        headers = internal_headers("forms-service")
    assert headers[REQUEST_ID_HEADER] == "req-123"
    identity = verify_service_token(headers[SERVICE_TOKEN_HEADER], audience="forms-service")
    assert identity.service == "core-service"  # SERVICE_NAME in the test settings
    assert identity.tenant_id == TENANT_A


def test_explicit_tenant_wins_over_current_tenant():
    with tenant_context(TENANT_A):
        headers = internal_headers("forms-service", tenant_id=TENANT_B)
    identity = verify_service_token(headers[SERVICE_TOKEN_HEADER], audience="forms-service")
    assert identity.tenant_id == TENANT_B


def test_outside_a_request_there_is_no_request_id_or_tenant():
    headers = internal_headers("forms-service")
    assert REQUEST_ID_HEADER not in headers
    identity = verify_service_token(headers[SERVICE_TOKEN_HEADER], audience="forms-service")
    assert identity.tenant_id is None


def test_full_round_trip_to_an_internal_endpoint():
    """Service A builds headers -> service B's endpoint accepts them.

    Service B sees the same tenant and request ID.
    """
    set_current_request_id("trace-me")
    with tenant_context(TENANT_A):
        headers = internal_headers("core-service")
    response = Client().get(
        "/internal/ping/",
        HTTP_X_SERVICE_TOKEN=headers[SERVICE_TOKEN_HEADER],
        HTTP_X_REQUEST_ID=headers[REQUEST_ID_HEADER],
    )
    assert response.status_code == 200
    assert response.json()["tenant_id"] == str(TENANT_A)
    assert response["X-Request-ID"] == "trace-me"
