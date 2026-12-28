"""Tests for platform_common.user_token (decision 0023)."""

import base64
import json
import time
import uuid
from datetime import timedelta

import jwt
import pytest
from django.conf import settings as django_settings
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from rest_framework.test import APIClient

from platform_common.tenancy.context import get_current_tenant, reset_current_tenant
from platform_common.user_token import (
    ALL_ROLES,
    PASSWORD_CHANGE_REQUIRED,
    HasRole,
    UserTokenAuthentication,
    UserTokenError,
    create_access_token,
    verify_access_token,
)

USER = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
URL = "/dashboard/ping/"


@pytest.fixture(autouse=True)
def clean_tenant():
    reset_current_tenant()
    yield
    reset_current_tenant()


def now():
    return int(time.time())


def claims(**changes):
    """Claims exactly as core's issue_access_token() writes them (0016)."""
    base = {
        "typ": "access", "sub": str(USER), "tenant_id": str(TENANT), "role": "admin",
        "iat": now(), "exp": now() + 900, "jti": str(uuid.uuid4()), "iss": "nexora-core",
    }  # fmt: skip
    base.update(changes)
    return {k: v for k, v in base.items() if v is not ...}


def raw(payload, *, secret=None, algorithm="HS256"):
    return jwt.encode(payload, secret or django_settings.JWT_SECRET_KEY, algorithm=algorithm)


def b64url(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def service_claims():  # a service-to-service token, not a login
    return {"iss": "chat-service", "aud": "forms-service", "iat": now(), "exp": now() + 60}


BAD_TOKENS = {
    "wrong secret": lambda: raw(claims(), secret="y" * 40),
    "expired": lambda: raw(claims(iat=now() - 1000, exp=now() - 60)),
    "refresh token": lambda: raw(claims(typ="refresh")),
    "other issuer": lambda: raw(claims(iss="chat-service")),
    "alg none": lambda: f"{b64url({'alg': 'none', 'typ': 'JWT'})}.{b64url(claims())}.",
    "other algorithm": lambda: raw(claims(), algorithm="HS512"),
    "no role": lambda: raw(claims(role=...)),
    "unknown role": lambda: raw(claims(role="superadmin")),
    "no tenant": lambda: raw(claims(tenant_id=...)),
    "bad tenant": lambda: raw(claims(tenant_id="not-a-uuid")),
    "bad user": lambda: raw(claims(sub="1")),
    "no jti": lambda: raw(claims(jti=...)),
    "lives too long": lambda: raw(claims(exp=now() + 7200)),
    "service token": lambda: raw(service_claims(), secret=django_settings.SERVICE_TOKEN_SECRET),
    "pwd_change not true/false": lambda: raw(claims(pwd_change="yes")),
    "pwd_change as 1": lambda: raw(claims(pwd_change=1)),
    "garbage": lambda: "a.b.c",
    "empty": lambda: "",
}


def test_a_token_as_core_writes_it_is_accepted():
    user = verify_access_token(raw(claims()))
    assert (user.id, user.tenant_id, user.role) == (USER, TENANT, "admin")
    assert user.is_authenticated and not user.is_anonymous


def test_create_access_token_round_trip():
    token = create_access_token(USER, TENANT, "viewer", lifetime=timedelta(minutes=5))
    user = verify_access_token(token)
    assert (user.id, user.tenant_id, user.role) == (USER, TENANT, "viewer")
    assert user.expires_at - now() <= 300
    with pytest.raises(ValueError):
        create_access_token(USER, TENANT, "superadmin")


@pytest.mark.parametrize("name", BAD_TOKENS)
def test_bad_tokens_are_refused(name):
    with pytest.raises(UserTokenError):
        verify_access_token(BAD_TOKENS[name]())


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_a_missing_or_short_secret_is_a_setup_error(secret):
    token = raw(claims())
    with override_settings(JWT_SECRET_KEY=secret), pytest.raises(ImproperlyConfigured):
        verify_access_token(token)


# ---------------------------------------------------------------- in a DRF view


def get(token=None, header=None):
    client = APIClient()
    if header is not None:
        client.credentials(HTTP_AUTHORIZATION=header)
    elif token is not None:
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client.get(URL)


def test_an_admin_gets_in_and_the_tenant_is_set_for_the_request():
    response = get(create_access_token(USER, TENANT, "admin"))
    assert response.status_code == 200
    assert response.json()["tenant_id"] == str(TENANT)
    assert get_current_tenant() is None  # cleared again after the request


def test_no_token_is_401_with_a_bearer_challenge():
    response = get()
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == 'Bearer realm="api"'
    assert response.json()["error"]["code"] == "not_authenticated"


@pytest.mark.parametrize("name", ["expired", "refresh token", "alg none", "wrong secret"])
def test_a_bad_token_is_401_with_one_message(name):
    response = get(BAD_TOKENS[name]())
    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Invalid or expired token."


@pytest.mark.parametrize("header", ["Bearer", "Bearer a b", "Bearer é"])
def test_a_broken_header_is_401(header):
    assert get(header=header).status_code == 401


@pytest.mark.parametrize("role", sorted(set(ALL_ROLES) - {"owner", "admin"}))
def test_another_role_is_403(role):
    response = get(create_access_token(USER, TENANT, role))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


def test_has_role_refuses_unknown_roles():
    with pytest.raises(ValueError):
        HasRole.of("owner", "root")
    with pytest.raises(ValueError):
        HasRole.of()


# ---------------------------------------------------------------- temporary passwords (0029)


def test_a_normal_token_has_no_password_change_flag():
    assert verify_access_token(raw(claims())).must_change_password is False
    assert "pwd_change" not in jwt.decode(
        create_access_token(USER, TENANT, "admin"), options={"verify_signature": False}
    )


def test_the_password_change_claim_is_read():
    assert verify_access_token(raw(claims(pwd_change=True))).must_change_password is True
    assert verify_access_token(raw(claims(pwd_change=False))).must_change_password is False
    token = create_access_token(USER, TENANT, "agent", must_change_password=True)
    assert jwt.decode(token, options={"verify_signature": False})["pwd_change"] is True


@pytest.mark.parametrize("role", ALL_ROLES)
def test_a_temporary_password_login_is_refused_with_cores_answer(role):
    response = get(create_access_token(USER, TENANT, role, must_change_password=True))

    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "permission_denied"
    assert error["message"] == PASSWORD_CHANGE_REQUIRED == "Choose your own password first."
    assert get_current_tenant() is None  # the tenant was never set


def test_after_the_change_the_new_token_works():
    assert get(create_access_token(USER, TENANT, "admin")).status_code == 200


def test_services_calling_the_authentication_directly_are_refused_too():
    # chat-service calls UserTokenAuthentication().authenticate() itself (history readers)
    from rest_framework.exceptions import PermissionDenied
    from rest_framework.test import APIRequestFactory

    token = create_access_token(USER, TENANT, "agent", must_change_password=True)
    request = APIRequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {token}")
    with pytest.raises(PermissionDenied):
        UserTokenAuthentication().authenticate(request)


# ---------------------------------------------------------------------
# Decision 0033: the permissions the owner gave the role travel in the token ("perms")
# ---------------------------------------------------------------------
def test_permissions_travel_in_the_token():
    token = create_access_token(
        USER, TENANT, "custom", permissions=["knowledge.view", "conversations.view"]
    )

    user = verify_access_token(token)

    assert user.role == "custom"
    assert user.permissions == frozenset({"knowledge.view", "conversations.view"})
    assert user.can("conversations.view")
    assert not user.can("knowledge.edit", roles_before=("custom",))  # perms decide


def test_tokens_without_permissions_fall_back_to_the_old_roles():
    user = verify_access_token(create_access_token(USER, TENANT, "agent"))

    assert user.permissions is None
    assert user.can("conversations.view", roles_before=("owner", "agent"))
    assert not user.can("conversations.view", roles_before=("owner",))


@pytest.mark.parametrize("perms", ["knowledge.view", [1, 2], {"a": 1}])
def test_permissions_that_are_not_a_list_of_texts_are_refused(perms):
    token = raw({**claims(), "perms": perms})

    with pytest.raises(UserTokenError):
        verify_access_token(token)
