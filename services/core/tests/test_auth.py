"""B10: register, login, refresh, logout, me - and the token rules."""

import uuid
from datetime import timedelta

import jwt
import pytest
from django.conf import settings

from accounts.models import RefreshToken, User, UserDirectory
from accounts.tokens import ALGORITHM, ISSUER, decode_token
from platform_common.tenancy.context import tenant_context
from platform_common.tenancy.db import tenant_transaction
from tenants.models import Tenant
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db

REGISTER = "/v1/auth/register"
LOGIN = "/v1/auth/login"
REFRESH = "/v1/auth/refresh"
LOGOUT = "/v1/auth/logout"
ME = "/v1/auth/me"


def login(api, email, password=PASSWORD):
    return api.post(LOGIN, {"email": email, "password": password}, format="json")


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def error_code(response):
    return response.json()["error"]["code"]


# ---------------------------------------------------------------------
# Register
# ---------------------------------------------------------------------
def test_register_creates_the_company_and_its_owner_and_logs_in(api):
    response = api.post(
        REGISTER,
        {
            "company_name": "Initech",
            "name": "Peter",
            "email": "Peter@Initech.TEST",
            "password": PASSWORD,
        },
        format="json",
    )

    assert response.status_code == 201
    body = response.json()
    assert body["tenant"]["name"] == "Initech"
    assert body["user"]["email"] == "peter@initech.test"
    assert body["user"]["role"] == "owner"
    assert body["user"]["last_login_at"] is not None

    # The new tenant and owner exist, and the token works
    me = api.get(ME, **bearer(body["access"]))
    assert me.status_code == 200
    assert me.json()["tenant"] == body["tenant"]
    with tenant_context(body["tenant"]["id"]):
        assert Tenant.objects.get().name == "Initech"


def test_register_refuses_an_email_that_is_already_used(api, tenant_a):
    response = api.post(
        REGISTER,
        {"company_name": "Copy", "name": "X", "email": "OWNER@acme.test", "password": PASSWORD},
        format="json",
    )

    assert response.status_code == 400
    assert error_code(response) == "validation_error"
    assert "email" in response.json()["error"]["details"]


def register(api, company, email):
    return api.post(
        REGISTER,
        {"company_name": company, "name": "Peter", "email": email, "password": PASSWORD},
        format="json",
    )


@pytest.mark.parametrize("same", ["Initech Pvt. Ltd", "  INITECH pvt ltd ", "initech-pvt-ltd"])
def test_the_same_company_cannot_register_twice(api, same):
    """Decision 0040: compared on letters and digits, any case, spacing and punctuation."""
    assert register(api, "Initech Pvt Ltd", "peter@initech.test").status_code == 201

    again = register(api, same, "bill@initech.test")

    assert again.status_code == 400
    details = again.json()["error"]["details"]
    assert details["company_name"][0].startswith("A company with this name is already registered")
    assert login(api, "bill@initech.test").status_code == 401  # nothing was created


def test_other_companies_and_names_without_letters(api):
    assert register(api, "Initech", "peter@initech.test").status_code == 201
    assert register(api, "Initech Labs", "anna@labs.test").status_code == 201  # different

    nothing = register(api, "--- !!!", "zed@zed.test")

    assert nothing.status_code == 400
    assert nothing.json()["error"]["details"]["company_name"] == [
        "Enter a company name with letters or numbers."
    ]


@pytest.mark.parametrize("password", ["short1", "12345678901", "password123", "initech-peter"])
def test_register_refuses_weak_passwords(api, password):
    response = api.post(
        REGISTER,
        {
            "company_name": "Initech",
            "name": "Peter",
            "email": "peter@initech.test",
            "password": password,
        },
        format="json",
    )

    assert response.status_code == 400
    assert "password" in response.json()["error"]["details"]
    assert not UserDirectory.objects.filter(email="peter@initech.test").exists()


# ---------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------
def test_login_returns_tokens_and_the_user(api, tenant_a):
    response = login(api, "Agent@ACME.test")  # emails are not case-sensitive

    assert response.status_code == 200
    body = response.json()
    assert body["user"]["id"] == str(tenant_a.agent.id)
    claims = decode_token(body["access"], "access")
    assert claims["tenant_id"] == str(tenant_a.tenant.id)
    assert claims["role"] == "agent"
    assert api.get(ME, **bearer(body["access"])).json()["email"] == "agent@acme.test"


def test_login_updates_last_login(api, tenant_a):
    login(api, "agent@acme.test")

    with tenant_context(tenant_a.tenant.id):
        assert User.objects.get(id=tenant_a.agent.id).last_login is not None


@pytest.mark.parametrize(
    "email, password",
    [("agent@acme.test", "wrong-password"), ("nobody@acme.test", PASSWORD)],
)
def test_wrong_password_and_unknown_email_give_the_same_answer(api, tenant_a, email, password):
    response = login(api, email, password)

    assert response.status_code == 401
    assert error_code(response) == "not_authenticated"
    assert response.json()["error"]["message"] == "Invalid email or password."


def test_deactivated_users_cannot_log_in(api, tenant_a):
    with tenant_transaction(tenant_a.tenant.id):
        User.objects.filter(id=tenant_a.agent.id).update(is_active=False)

    assert login(api, "agent@acme.test").status_code == 401


def test_users_of_a_suspended_company_cannot_log_in(api, tenant_a):
    with tenant_transaction(tenant_a.tenant.id):
        Tenant.objects.update(status=Tenant.Status.SUSPENDED)

    assert login(api, "owner@acme.test").status_code == 401


# ---------------------------------------------------------------------
# Refresh (rotation and reuse detection)
# ---------------------------------------------------------------------
def test_refresh_returns_a_new_pair_and_retires_the_old_refresh_token(api, tenant_a):
    first = login(api, "agent@acme.test").json()

    response = api.post(REFRESH, {"refresh": first["refresh"]}, format="json")

    assert response.status_code == 200
    second = response.json()
    assert second["refresh"] != first["refresh"]
    assert api.get(ME, **bearer(second["access"])).status_code == 200


def test_reusing_an_old_refresh_token_logs_the_whole_login_out(api, tenant_a):
    first = login(api, "agent@acme.test").json()
    second = api.post(REFRESH, {"refresh": first["refresh"]}, format="json").json()

    # The old token again: probably stolen
    reuse = api.post(REFRESH, {"refresh": first["refresh"]}, format="json")
    assert reuse.status_code == 401
    assert error_code(reuse) == "not_authenticated"

    # ...so the newest token of that login no longer works either
    assert api.post(REFRESH, {"refresh": second["refresh"]}, format="json").status_code == 401


def test_other_logins_survive_a_reused_token(api, tenant_a):
    laptop = login(api, "agent@acme.test").json()
    phone = login(api, "agent@acme.test").json()
    api.post(REFRESH, {"refresh": laptop["refresh"]}, format="json")
    api.post(REFRESH, {"refresh": laptop["refresh"]}, format="json")  # reuse

    assert api.post(REFRESH, {"refresh": phone["refresh"]}, format="json").status_code == 200


def test_an_access_token_cannot_be_used_as_a_refresh_token(api, tenant_a):
    access = login(api, "agent@acme.test").json()["access"]

    assert api.post(REFRESH, {"refresh": access}, format="json").status_code == 401


def test_refresh_fails_once_the_user_is_deactivated(api, tenant_a):
    tokens = login(api, "agent@acme.test").json()
    with tenant_transaction(tenant_a.tenant.id):
        User.objects.filter(id=tenant_a.agent.id).update(is_active=False)

    assert api.post(REFRESH, {"refresh": tokens["refresh"]}, format="json").status_code == 401


def test_expired_refresh_tokens_are_refused(api, tenant_a):
    tokens = login(api, "agent@acme.test").json()
    jti = decode_token(tokens["refresh"], "refresh")["jti"]
    with tenant_transaction(tenant_a.tenant.id):
        RefreshToken.objects.filter(id=jti).update(expires_at="2000-01-01T00:00:00Z")

    assert api.post(REFRESH, {"refresh": tokens["refresh"]}, format="json").status_code == 401


# ---------------------------------------------------------------------
# Logout
# ---------------------------------------------------------------------
def test_logout_revokes_the_refresh_token(api, tenant_a):
    tokens = login(api, "agent@acme.test").json()

    response = api.post(
        LOGOUT, {"refresh": tokens["refresh"]}, format="json", **bearer(tokens["access"])
    )

    assert response.status_code == 204
    assert api.post(REFRESH, {"refresh": tokens["refresh"]}, format="json").status_code == 401


def test_logout_refuses_someone_elses_refresh_token(api, tenant_a):
    mine = login(api, "agent@acme.test").json()
    theirs = login(api, "viewer@acme.test").json()

    response = api.post(
        LOGOUT, {"refresh": theirs["refresh"]}, format="json", **bearer(mine["access"])
    )

    assert response.status_code == 400
    assert api.post(REFRESH, {"refresh": theirs["refresh"]}, format="json").status_code == 200


def test_logout_needs_a_login(api):
    response = api.post(LOGOUT, {"refresh": "x"}, format="json")

    assert response.status_code == 401


# ---------------------------------------------------------------------
# Me, and what makes an access token invalid
# ---------------------------------------------------------------------
def test_me_returns_the_user_and_company(login_as, tenant_a):
    response = login_as(tenant_a.agent).get(ME)

    assert response.status_code == 200
    assert response.json() == {
        "id": str(tenant_a.agent.id),
        "email": "agent@acme.test",
        "name": tenant_a.agent.name,
        "role": "agent",
        "custom_role": None,
        # what the role may do (decision 0033): a Handoff specialist's defaults
        "permissions": [
            "branding.view",
            "conversations.view",
            "handoff.reply",
            "handoff.specialist",
            "handoff.view",
        ],
        "must_change_password": False,
        "tenant": {"id": str(tenant_a.tenant.id), "name": "Acme"},
        "hidden_features": [],
        "available": False,
    }


def test_me_without_a_token_is_401(api):
    response = api.get(ME)

    assert response.status_code == 401
    assert error_code(response) == "not_authenticated"
    assert response["WWW-Authenticate"].startswith("Bearer")


def _forged(tenant_a, key, **changes):
    claims = {
        "typ": "access",
        "sub": str(tenant_a.agent.id),
        "tenant_id": str(tenant_a.tenant.id),
        "role": "agent",
        "iat": 1_700_000_000,
        "exp": 4_000_000_000,
        "jti": str(uuid.uuid4()),
        "iss": ISSUER,
    }
    claims.update(changes)
    return jwt.encode(claims, key, algorithm=ALGORITHM)


@pytest.mark.parametrize(
    "make_token",
    [
        lambda t: "not-a-jwt",
        lambda t: _forged(t, "a-different-secret-that-is-long-enough!!"),  # wrong key
        lambda t: _forged(t, settings.JWT_SECRET_KEY, exp=1_700_000_100),  # expired
        lambda t: _forged(t, settings.JWT_SECRET_KEY, typ="refresh"),  # wrong type
        lambda t: _forged(t, settings.JWT_SECRET_KEY, iss="someone-else"),  # wrong issuer
    ],
    ids=["garbage", "wrong-key", "expired", "refresh-type", "wrong-issuer"],
)
def test_invalid_access_tokens_are_401(api, tenant_a, make_token):
    response = api.get(ME, **bearer(make_token(tenant_a)))

    assert response.status_code == 401


def test_a_token_with_another_tenant_id_finds_no_user(api, tenant_a, tenant_b):
    # Even a correctly signed token cannot reach a user through another tenant:
    # RLS hides tenant A's user while tenant B is set
    token = _forged(tenant_a, settings.JWT_SECRET_KEY, tenant_id=str(tenant_b.tenant.id))

    assert api.get(ME, **bearer(token)).status_code == 401


def test_deactivation_stops_an_access_token_immediately(login_as, tenant_a):
    client = login_as(tenant_a.agent)
    with tenant_transaction(tenant_a.tenant.id):
        User.objects.filter(id=tenant_a.agent.id).update(is_active=False)

    assert client.get(ME).status_code == 401


def test_token_lifetimes_match_the_contract():
    assert settings.ACCESS_TOKEN_LIFETIME == timedelta(minutes=15)
    assert settings.REFRESH_TOKEN_LIFETIME == timedelta(days=7)


def test_swagger_still_works_when_a_token_is_sent(login_as, tenant_a):
    # The docs pages ignore logins (they run outside a database transaction)
    assert login_as(tenant_a.agent).get("/v1/schema/").status_code == 200
