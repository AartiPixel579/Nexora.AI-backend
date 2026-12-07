"""B10: managing users (/v1/users) and the rules that protect a company."""

import pytest

from accounts.models import User
from platform_common.tenancy.context import tenant_context
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db

USERS = "/v1/users"


def detail(user) -> str:
    return f"{USERS}/{user.id}"


def new_user(role="agent", email="new.agent@acme.test"):
    return {"email": email, "name": "New Person", "role": role, "password": PASSWORD}


# ---------------------------------------------------------------------
# List and get
# ---------------------------------------------------------------------
def test_list_shows_only_this_companys_users_in_pages(login_as, tenant_a, tenant_b):
    response = login_as(tenant_a.owner).get(USERS, {"page_size": 2})

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5 and body["page"] == 1 and body["page_size"] == 2
    assert len(body["items"]) == 2
    assert all(item["email"].endswith("@acme.test") for item in body["items"])


def test_list_can_filter_by_role_and_active(login_as, tenant_a):
    client = login_as(tenant_a.users["admin"])

    agents = client.get(USERS, {"role": "agent"}).json()["items"]
    inactive = client.get(USERS, {"is_active": "false"}).json()["items"]

    assert [user["email"] for user in agents] == ["agent@acme.test"]
    assert inactive == []


def test_another_companys_user_is_not_found(login_as, tenant_a, tenant_b):
    response = login_as(tenant_a.owner).get(detail(tenant_b.owner))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# ---------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------
def test_admin_creates_a_user_who_can_then_log_in(api, login_as, tenant_a):
    response = login_as(tenant_a.users["admin"]).post(USERS, new_user(), format="json")

    assert response.status_code == 201
    assert response.json()["role"] == "agent"
    login = api.post(
        "/v1/auth/login", {"email": "new.agent@acme.test", "password": PASSWORD}, format="json"
    )
    assert login.status_code == 200


def test_only_an_owner_can_create_an_owner(login_as, tenant_a):
    as_admin = login_as(tenant_a.users["admin"]).post(USERS, new_user("owner"), format="json")
    as_owner = login_as(tenant_a.owner).post(USERS, new_user("owner"), format="json")

    assert as_admin.status_code == 403
    assert as_owner.status_code == 201


def test_create_refuses_a_used_email_and_a_weak_password(login_as, tenant_a, tenant_b):
    client = login_as(tenant_a.owner)

    used = client.post(USERS, new_user(email="owner@globex.test"), format="json")
    weak = client.post(USERS, {**new_user(), "password": "12345678"}, format="json")

    assert used.status_code == 400 and "email" in used.json()["error"]["details"]
    assert weak.status_code == 400 and "password" in weak.json()["error"]["details"]


# ---------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------
def test_admin_changes_a_name_and_role(login_as, tenant_a):
    response = login_as(tenant_a.users["admin"]).patch(
        detail(tenant_a.agent), {"name": "Renamed", "role": "viewer"}, format="json"
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Renamed"
    assert response.json()["role"] == "viewer"


def test_admin_cannot_change_an_owner_or_make_someone_owner(login_as, tenant_a):
    client = login_as(tenant_a.users["admin"])

    assert client.patch(detail(tenant_a.owner), {"name": "X"}, format="json").status_code == 403
    assert client.patch(detail(tenant_a.agent), {"role": "owner"}, format="json").status_code == 403


def test_the_last_owner_cannot_be_demoted(login_as, tenant_a):
    response = login_as(tenant_a.owner).patch(
        detail(tenant_a.owner), {"role": "admin"}, format="json"
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


def test_an_owner_can_step_down_when_another_owner_exists(login_as, tenant_a):
    client = login_as(tenant_a.owner)
    client.patch(detail(tenant_a.users["admin"]), {"role": "owner"}, format="json")

    response = client.patch(detail(tenant_a.owner), {"role": "admin"}, format="json")

    assert response.status_code == 200


def test_a_role_change_takes_effect_at_once(login_as, tenant_a):
    admin_client = login_as(tenant_a.users["admin"])
    login_as(tenant_a.owner).patch(
        detail(tenant_a.users["admin"]), {"role": "viewer"}, format="json"
    )

    # Same token as before, but the role is read from the database
    assert admin_client.get(USERS).status_code == 403


# ---------------------------------------------------------------------
# Deactivate (DELETE)
# ---------------------------------------------------------------------
def test_delete_deactivates_and_logs_the_user_out(api, login_as, tenant_a):
    tokens = api.post(
        "/v1/auth/login", {"email": "agent@acme.test", "password": PASSWORD}, format="json"
    ).json()

    response = login_as(tenant_a.owner).delete(detail(tenant_a.agent))

    assert response.status_code == 204
    with tenant_context(tenant_a.tenant.id):
        assert User.objects.get(id=tenant_a.agent.id).is_active is False  # row kept
    assert (
        api.post("/v1/auth/refresh", {"refresh": tokens["refresh"]}, format="json").status_code
        == 401
    )
    assert login_as(tenant_a.agent).get("/v1/auth/me").status_code == 401


def test_nobody_can_deactivate_themselves(login_as, tenant_a):
    admin = tenant_a.users["admin"]

    assert login_as(admin).delete(detail(admin)).status_code == 409


def test_admin_cannot_deactivate_an_owner(login_as, tenant_a):
    assert login_as(tenant_a.users["admin"]).delete(detail(tenant_a.owner)).status_code == 403


def test_an_owner_can_deactivate_another_owner(login_as, tenant_a):
    client = login_as(tenant_a.owner)
    second = client.post(USERS, new_user("owner", "second.owner@acme.test"), format="json")

    response = client.delete(f"{USERS}/{second.json()['id']}")

    assert response.status_code == 204


def test_deactivating_twice_is_fine(login_as, tenant_a):
    client = login_as(tenant_a.owner)

    assert client.delete(detail(tenant_a.agent)).status_code == 204
    assert client.delete(detail(tenant_a.agent)).status_code == 204
