"""B33 security tests: going beyond your role.

tests/test_roles.py (B10) checks that each role reaches exactly the endpoints the
contract gives it. Here a user who IS allowed on an endpoint tries to use it to gain
more power, or keeps using a login that should be dead. Every test passes only if the
attack fails.
"""

import pytest

from accounts.models import User
from platform_common.tenancy.db import tenant_transaction
from tenants.models import Tenant
from tests.conftest import PASSWORD, make_ticket, reload_ticket

pytestmark = [pytest.mark.django_db, pytest.mark.security]


def role_of(tenant, user) -> str:
    with tenant_transaction(tenant.tenant.id):
        return User.objects.get(id=user.id).role


def active(tenant, user) -> bool:
    with tenant_transaction(tenant.tenant.id):
        return User.objects.get(id=user.id).is_active


# ---------------------------------------------------------------------
# Raising your own role, or touching an owner
# ---------------------------------------------------------------------
def test_an_admin_cannot_make_themselves_owner(tenant_a, login_as):
    admin = tenant_a.users["admin"]

    response = login_as(admin).patch(f"/v1/users/{admin.id}", {"role": "owner"}, format="json")

    assert response.status_code == 403
    assert role_of(tenant_a, admin) == "admin"


def test_an_admin_cannot_create_an_owner(tenant_a, login_as):
    body = {"email": "boss@acme.test", "name": "Boss", "role": "owner", "password": PASSWORD}

    response = login_as(tenant_a.users["admin"]).post("/v1/users", body, format="json")

    assert response.status_code == 403
    with tenant_transaction(tenant_a.tenant.id):
        assert not User.objects.filter(email="boss@acme.test").exists()


def test_an_admin_cannot_demote_an_owner(tenant_a, login_as):
    response = login_as(tenant_a.users["admin"]).patch(
        f"/v1/users/{tenant_a.owner.id}", {"role": "viewer"}, format="json"
    )

    assert response.status_code == 403
    assert role_of(tenant_a, tenant_a.owner) == "owner"


def test_an_admin_cannot_deactivate_an_owner(tenant_a, login_as):
    response = login_as(tenant_a.users["admin"]).delete(f"/v1/users/{tenant_a.owner.id}")

    assert response.status_code == 403
    assert active(tenant_a, tenant_a.owner)


@pytest.mark.parametrize("role", ["knowledge_editor", "agent", "viewer"])
def test_other_roles_cannot_change_their_own_role(tenant_a, login_as, role):
    me = tenant_a.users[role]

    response = login_as(me).patch(f"/v1/users/{me.id}", {"role": "admin"}, format="json")

    assert response.status_code == 403
    assert role_of(tenant_a, me) == role


def test_the_last_owner_cannot_be_demoted(tenant_a, login_as):
    owner = tenant_a.owner

    response = login_as(owner).patch(f"/v1/users/{owner.id}", {"role": "admin"}, format="json")

    assert response.status_code == 409
    assert role_of(tenant_a, owner) == "owner"


def test_nobody_can_deactivate_themselves(tenant_a, login_as):
    owner = tenant_a.owner

    response = login_as(owner).delete(f"/v1/users/{owner.id}")

    assert response.status_code == 409
    assert active(tenant_a, owner)


def test_unknown_fields_cannot_sneak_in_more_power(tenant_a, login_as):
    viewer = tenant_a.users["viewer"]
    body = {"name": "Vik", "is_superuser": True, "is_staff": True, "tenant": "x"}

    login_as(tenant_a.owner).patch(f"/v1/users/{viewer.id}", body, format="json")

    with tenant_transaction(tenant_a.tenant.id):
        row = User.objects.get(id=viewer.id)
    assert (row.name, row.role, row.tenant_id) == ("Vik", "viewer", tenant_a.tenant.id)
    # There is no hidden "super user" switch at all: power comes only from the role
    field_names = {f.name for f in User._meta.get_fields()}
    assert not field_names & {"is_superuser", "is_staff", "groups", "user_permissions"}


# ---------------------------------------------------------------------
# Logins that should be dead
# ---------------------------------------------------------------------
def test_a_deactivated_users_access_token_stops_working_at_once(tenant_a, login_as):
    viewer = tenant_a.users["viewer"]
    their_client = login_as(viewer)  # a still-valid access token
    assert their_client.get("/v1/auth/me").status_code == 200

    login_as(tenant_a.owner).delete(f"/v1/users/{viewer.id}")

    assert their_client.get("/v1/auth/me").status_code == 401


def test_a_deactivated_users_refresh_token_stops_working(tenant_a, api, login_as):
    viewer = tenant_a.users["viewer"]
    refresh = api.post(
        "/v1/auth/login", {"email": viewer.email, "password": PASSWORD}, format="json"
    ).json()["refresh"]

    login_as(tenant_a.owner).delete(f"/v1/users/{viewer.id}")

    assert api.post("/v1/auth/refresh", {"refresh": refresh}, format="json").status_code == 401


def test_a_suspended_company_is_locked_out(tenant_a, api, login_as):
    owner_client = login_as(tenant_a.owner)
    with tenant_transaction(tenant_a.tenant.id):
        Tenant.objects.filter(id=tenant_a.tenant.id).update(status=Tenant.Status.SUSPENDED)

    assert owner_client.get("/v1/auth/me").status_code == 401
    login = api.post(
        "/v1/auth/login", {"email": tenant_a.owner.email, "password": PASSWORD}, format="json"
    )
    assert login.status_code == 401


def test_a_logged_out_refresh_token_cannot_be_used(tenant_a, api, login_as):
    refresh = api.post(
        "/v1/auth/login", {"email": tenant_a.owner.email, "password": PASSWORD}, format="json"
    ).json()["refresh"]

    login_as(tenant_a.owner).post("/v1/auth/logout", {"refresh": refresh}, format="json")

    assert api.post("/v1/auth/refresh", {"refresh": refresh}, format="json").status_code == 401


def test_nobody_can_log_out_someone_elses_login(tenant_a, api, login_as):
    admin = tenant_a.users["admin"]
    their_refresh = api.post(
        "/v1/auth/login", {"email": admin.email, "password": PASSWORD}, format="json"
    ).json()["refresh"]

    response = login_as(tenant_a.users["viewer"]).post(
        "/v1/auth/logout", {"refresh": their_refresh}, format="json"
    )

    assert response.status_code == 400
    assert (
        api.post("/v1/auth/refresh", {"refresh": their_refresh}, format="json").status_code == 200
    )


# ---------------------------------------------------------------------
# Agents and other people's tickets
# ---------------------------------------------------------------------
def test_an_agent_cannot_take_a_ticket_from_another_agent(tenant_a, login_as):
    ticket = make_ticket(tenant_a, assignee=tenant_a.users["admin"], status="assigned")

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/assign", {"assignee_id": str(tenant_a.agent.id)}, format="json"
    )

    assert response.status_code == 403
    assert reload_ticket(ticket).assignee_id == tenant_a.users["admin"].id


def test_an_agent_cannot_assign_a_ticket_to_someone_else(tenant_a, login_as):
    ticket = make_ticket(tenant_a)

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/assign",
        {"assignee_id": str(tenant_a.users["admin"].id)},
        format="json",
    )

    assert response.status_code == 403
    assert reload_ticket(ticket).assignee_id is None


@pytest.mark.parametrize("action", ["replies", "resolve", "reopen"])
def test_an_agent_cannot_act_on_someone_elses_ticket(tenant_a, login_as, action):
    status = "resolved" if action == "reopen" else "assigned"
    ticket = make_ticket(tenant_a, assignee=tenant_a.users["admin"], status=status)
    body = {"message": "hi", "used_suggestion": False} if action == "replies" else {}

    response = login_as(tenant_a.agent).post(
        f"/v1/tickets/{ticket.id}/{action}", body, format="json"
    )

    assert response.status_code == 403
    assert reload_ticket(ticket).status == status


def test_a_ticket_cannot_be_assigned_to_a_viewer(tenant_a, login_as):
    ticket = make_ticket(tenant_a)

    response = login_as(tenant_a.owner).post(
        f"/v1/tickets/{ticket.id}/assign",
        {"assignee_id": str(tenant_a.users["viewer"].id)},
        format="json",
    )

    assert response.status_code == 400
    assert reload_ticket(ticket).assignee_id is None
