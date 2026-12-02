"""Tests for platform_common.tenancy.service_token."""
import base64
import json
import time
import uuid

import jwt
import pytest
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from rest_framework.test import APIClient

from platform_common.tenancy.context import get_current_tenant, reset_current_tenant
from platform_common.tenancy.service_token import (
    ServiceTokenError,
    create_service_token,
    verify_service_token,
)

TENANT_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
TENANT_B = uuid.UUID("22222222-2222-2222-2222-222222222222")
PING_URL = "/internal/ping/"


@pytest.fixture(autouse=True)
def clean_tenant():
    reset_current_tenant()
    yield
    reset_current_tenant()


# ---------------------------------------------------------------- helpers

def now():
    return int(time.time())


def make_token(caller="chat-service", audience="core-service", **kwargs):
    """A real token, created the way chat-service would create it."""
    with override_settings(SERVICE_NAME=caller):
        return create_service_token(audience, **kwargs)


def base_claims(**changes):
    claims = {
        "iss": "chat-service",
        "aud": "core-service",
        "iat": now(),
        "exp": now() + 60,
        "jti": uuid.uuid4().hex,
    }
    claims.update(changes)
    return claims


def without(claims, key):
    claims = dict(claims)
    del claims[key]
    return claims


def raw_token(claims, *, secret=None, algorithm="HS256"):
    """A hand-made token, to test what happens with unusual or wrong tokens."""
    return jwt.encode(
        claims, secret or django_settings.SERVICE_TOKEN_SECRET, algorithm=algorithm
    )


def b64url(data):
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def alg_none_token():
    """An attacker's token with no signature at all."""
    return f"{b64url({'alg': 'none', 'typ': 'JWT'})}.{b64url(base_claims())}."


def tampered_token():
    """A valid token whose payload was changed afterwards (signature no longer matches)."""
    header, _payload, signature = make_token(tenant_id=TENANT_A).split(".")
    return f"{header}.{b64url(base_claims(tenant_id=str(TENANT_B)))}.{signature}"


# Every kind of bad token. Each one must be rejected.
BAD_TOKENS = {
    "wrong secret": lambda: raw_token(base_claims(), secret="x" * 40),
    "expired": lambda: raw_token(base_claims(iat=now() - 120, exp=now() - 60)),
    "wrong audience": lambda: make_token(audience="forms-service"),
    "tampered payload": tampered_token,
    "alg none": alg_none_token,
    "other algorithm": lambda: raw_token(base_claims(), algorithm="HS512"),
    "missing jti": lambda: raw_token(without(base_claims(), "jti")),
    "missing exp": lambda: raw_token(without(base_claims(), "exp")),
    "missing iss": lambda: raw_token(without(base_claims(), "iss")),
    "empty iss": lambda: raw_token(base_claims(iss="")),
    "lives too long": lambda: raw_token(base_claims(exp=now() + 3600)),
    "invalid tenant_id": lambda: raw_token(base_claims(tenant_id="not-a-uuid")),
    "garbage": lambda: "not-a-jwt",
    "garbage with dots": lambda: "aaa.bbb.ccc",
    "empty": lambda: "",
}


# ---------------------------------------------------------------- create + verify

def test_valid_token_is_accepted():
    identity = verify_service_token(make_token())
    assert identity.service == "chat-service"
    assert identity.tenant_id is None
    assert identity.is_authenticated is True


def test_tenant_id_is_carried_as_uuid():
    identity = verify_service_token(make_token(tenant_id=str(TENANT_A)))
    assert identity.tenant_id == TENANT_A
    assert isinstance(identity.tenant_id, uuid.UUID)


def test_token_contains_the_agreed_claims():
    token = make_token(tenant_id=TENANT_A)
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["iss"] == "chat-service"
    assert claims["aud"] == "core-service"
    assert claims["exp"] - claims["iat"] == 60
    assert claims["jti"]
    assert claims["tenant_id"] == str(TENANT_A)


def test_every_token_has_a_unique_id():
    ids = {verify_service_token(make_token()).token_id for _ in range(20)}
    assert len(ids) == 20


def test_slightly_expired_token_is_accepted_within_leeway():
    token = raw_token(base_claims(iat=now() - 65, exp=now() - 5))
    assert verify_service_token(token).service == "chat-service"


@pytest.mark.parametrize("case", list(BAD_TOKENS))
def test_bad_token_is_rejected(case):
    with pytest.raises(ServiceTokenError):
        verify_service_token(BAD_TOKENS[case]())


def test_missing_token_is_rejected():
    with pytest.raises(ServiceTokenError):
        verify_service_token(None)


# ---------------------------------------------------------------- creating tokens

def test_create_requires_audience():
    with pytest.raises(ValueError):
        create_service_token("")


@pytest.mark.parametrize("lifetime", [0, -1, 301, 3600])
def test_create_rejects_bad_lifetime(lifetime):
    with pytest.raises(ValueError):
        create_service_token("core-service", lifetime_seconds=lifetime)


def test_create_rejects_invalid_tenant_id():
    with pytest.raises(ValueError):
        create_service_token("core-service", tenant_id="not-a-uuid")


# ---------------------------------------------------------------- configuration

def test_short_secret_is_refused(settings):
    settings.SERVICE_TOKEN_SECRET = "too-short"
    with pytest.raises(ImproperlyConfigured):
        create_service_token("core-service")
    with pytest.raises(ImproperlyConfigured):
        verify_service_token("aaa.bbb.ccc")


def test_missing_service_name_is_refused(settings):
    settings.SERVICE_NAME = ""
    with pytest.raises(ImproperlyConfigured):
        create_service_token("core-service")


# ---------------------------------------------------------------- DRF endpoint

def test_endpoint_accepts_valid_token_and_sets_tenant():
    response = APIClient().get(
        PING_URL, HTTP_X_SERVICE_TOKEN=make_token(tenant_id=TENANT_A)
    )
    assert response.status_code == 200
    body = response.json()
    assert body["caller"] == "chat-service"
    assert body["tenant_id"] == str(TENANT_A)



def test_endpoint_without_token_returns_401():
    response = APIClient().get(PING_URL)
    assert response.status_code == 401


@pytest.mark.parametrize("case", list(BAD_TOKENS))
def test_endpoint_rejects_bad_token_with_401(case):
    response = APIClient().get(PING_URL, HTTP_X_SERVICE_TOKEN=BAD_TOKENS[case]())
    assert response.status_code == 401
    assert get_current_tenant() is None  # a bad token never sets a tenant