"""Roles decided by the owner (decision 0033): ready-made roles keep their old rights until
the owner changes them; the owner creates roles, ticks permissions, gives them to people."""

import jwt
import pytest
from django.conf import settings
from roles import catalogue
from roles.models import Role

from accounts.models import User
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db

ROLES = "/v1/roles"
PERMISSIONS = "/v1/permissions"
SOURCES = "/v1/knowledge-sources"
KEYS = "/v1/api-keys"
ME = "/v1/auth/me"
USERS = "/v1/users"


def create(client, name="Support lead", permissions=("knowledge.view", "analytics.view")):
    return client.post(ROLES, {"name": name, "permissions": list(permissions)}, format="json")


def teammate_with(tenant, owner_client, role_id, email="lead@acme.test"):
    response = owner_client.post(
        USERS,
        {"email": email, "name": "Lead", "role_id": role_id, "password": PASSWORD},
        format="json",
    )
    assert response.status_code == 201, response.content
    with tenant_transaction(tenant.tenant.id):
        user = User.objects.select_related("custom_role").get(id=response.json()["id"])
        user.must_change_password = False
        user.save(update_fields=["must_change_password"])
    return user


def test_the_owner_sees_the_permissions_and_the_roles_with_their_defaults(tenant_a, login_as):
    owner = login_as(tenant_a.owner)

    permissions = owner.get(PERMISSIONS).json()["items"]
    assert [p["key"] for p in permissions] == [p.key for p in catalogue.PERMISSIONS]
    approve = next(p for p in permissions if p["key"] == "knowledge.approve")
    assert approve["needs"] == ["knowledge.view"] and approve["group"] == "Knowledge"

    roles = owner.get(ROLES).json()["items"]
    assert [r["key"] for r in roles] == ["owner", "admin", "knowledge_editor", "agent"]
    assert [r["name"] for r in roles] == [
        "Owner",
        "Admin",
        "Knowledge editor",
        "Handoff specialist",
    ]
    by_key = {r["key"]: r for r in roles}
    assert set(by_key["owner"]["permissions"]) == catalogue.ALL
    assert set(by_key["knowledge_editor"]["permissions"]) == catalogue.DEFAULTS["knowledge_editor"]
    assert by_key["knowledge_editor"]["is_default"] is True
    assert by_key["owner"]["people"] == 1


def test_admins_see_the_roles_to_give_them_but_cannot_change_them(tenant_a, login_as):
    admin = login_as(tenant_a.users["admin"])

    assert admin.get(ROLES).status_code == 200
    assert admin.get(PERMISSIONS).status_code == 403
    assert create(admin).status_code == 403
    assert admin.patch(f"{ROLES}/agent", {"permissions": []}, format="json").status_code == 403


def test_a_created_role_gives_exactly_its_permissions(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    role = create(owner).json()
    assert role["kind"] == "custom" and role["people"] == 0
    lead = teammate_with(tenant_a, owner, role["id"])
    client = login_as(lead)

    me = client.get(ME).json()
    assert me["role"] == "custom"
    assert me["custom_role"] == {"id": role["id"], "name": "Support lead"}
    assert me["permissions"] == ["analytics.view", "knowledge.view"]
    assert client.get(SOURCES).status_code == 200
    assert client.get("/v1/analytics/summary").status_code == 200
    assert client.post(SOURCES, {}, format="json").status_code == 403  # no knowledge.edit
    assert client.get(KEYS).status_code == 403
    assert client.get(USERS).status_code == 403
    # the token carries the permissions for the other services (chat)
    token = client._credentials["HTTP_AUTHORIZATION"].split()[1]
    claims = jwt.decode(
        token,
        settings.JWT_SECRET_KEY,
        algorithms=["HS256"],
        audience=None,
        options={"verify_iss": False},
    )
    assert claims["role"] == "custom"
    assert claims["perms"] == ["analytics.view", "knowledge.view"]
    assert owner.get(ROLES).json()["items"][-1]["people"] == 1


def test_changing_a_ready_made_role_takes_effect_at_once_and_can_be_reset(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    editor = login_as(tenant_a.users["knowledge_editor"])
    assert editor.get(SOURCES).status_code == 200

    changed = owner.patch(
        f"{ROLES}/knowledge_editor", {"permissions": ["analytics.view"]}, format="json"
    )

    assert changed.status_code == 200, changed.content
    assert changed.json()["is_default"] is False
    assert editor.get(SOURCES).status_code == 403
    assert editor.get("/v1/analytics/summary").status_code == 200

    assert owner.delete(f"{ROLES}/knowledge_editor").status_code == 204
    assert editor.get(SOURCES).status_code == 200
    reset = {r["key"]: r for r in owner.get(ROLES).json()["items"]}["knowledge_editor"]
    assert reset["is_default"] is True


def test_the_owner_can_give_a_ready_made_role_more_rights(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    defaults = sorted(catalogue.DEFAULTS["knowledge_editor"] | {"knowledge.approve"})

    owner.patch(f"{ROLES}/knowledge_editor", {"permissions": defaults}, format="json")

    me = login_as(tenant_a.users["knowledge_editor"]).get(ME).json()
    assert "knowledge.approve" in me["permissions"]


@pytest.mark.parametrize(
    "body, field",
    [
        ({"name": "Lead", "permissions": ["knowledge.edit"]}, "permissions"),  # needs view
        ({"name": "Lead", "permissions": ["flying"]}, "permissions"),
        ({"name": "Admin", "permissions": []}, "name"),  # a ready-made role's name
        ({"name": "", "permissions": []}, "name"),
        ({"name": "x" * 51, "permissions": []}, "name"),
    ],
)
def test_roles_are_checked(tenant_a, login_as, body, field):
    response = login_as(tenant_a.owner).post(ROLES, body, format="json")

    assert response.status_code == 400
    assert field in response.json()["error"]["details"]


def test_names_are_unique_ignoring_case(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    assert create(owner, name="Support lead").status_code == 201

    again = create(owner, name="support LEAD")

    assert again.status_code == 400


def test_at_most_20_roles_of_its_own(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    for number in range(20):
        assert create(owner, name=f"Role {number}").status_code == 201

    assert create(owner, name="One more").status_code == 409


def test_a_role_someone_has_cannot_be_removed(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    used = create(owner, name="Used").json()
    teammate_with(tenant_a, owner, used["id"])
    unused = create(owner, name="Unused").json()

    assert owner.delete(f"{ROLES}/{used['id']}").status_code == 409
    assert owner.delete(f"{ROLES}/{unused['id']}").status_code == 204
    assert owner.delete(f"{ROLES}/{unused['id']}").status_code == 404


def test_the_owner_role_is_fixed(tenant_a, login_as):
    owner = login_as(tenant_a.owner)

    assert owner.patch(f"{ROLES}/owner", {"permissions": []}, format="json").status_code == 409
    assert owner.delete(f"{ROLES}/owner").status_code == 409
    renamed = owner.patch(f"{ROLES}/admin", {"name": "Boss"}, format="json")
    assert renamed.status_code == 400  # ready-made roles keep their name


def test_a_role_can_be_renamed(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    role = create(owner).json()

    renamed = owner.patch(f"{ROLES}/{role['id']}", {"name": "Team lead"}, format="json")

    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Team lead"


def test_nobody_but_an_owner_gives_rights_they_do_not_have(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    more = create(owner, name="Reader", permissions=["conversations.view"]).json()
    less = create(owner, name="Knowledge reader", permissions=["knowledge.view"]).json()
    admin = login_as(tenant_a.users["admin"])  # admins have no conversations.view by default

    refused = admin.post(
        USERS,
        {"email": "x@acme.test", "name": "X", "role_id": more["id"], "password": PASSWORD},
        format="json",
    )
    allowed = admin.post(
        USERS,
        {"email": "y@acme.test", "name": "Y", "role_id": less["id"], "password": PASSWORD},
        format="json",
    )

    assert refused.status_code == 403
    assert allowed.status_code == 201
    assert allowed.json()["custom_role"]["name"] == "Knowledge reader"


def test_a_teammate_moves_between_a_ready_made_and_a_created_role(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    role = create(owner).json()
    riya = tenant_a.users["knowledge_editor"]

    moved = owner.patch(f"{USERS}/{riya.id}", {"role_id": role["id"]}, format="json")
    assert moved.status_code == 200
    assert moved.json()["role"] == "custom"
    back = owner.patch(f"{USERS}/{riya.id}", {"role": "admin"}, format="json")
    assert back.json()["role"] == "admin" and back.json()["custom_role"] is None

    both = owner.patch(
        f"{USERS}/{riya.id}", {"role": "admin", "role_id": role["id"]}, format="json"
    )
    assert both.status_code == 400
    assert owner.patch(f"{USERS}/{riya.id}", {"role": "custom"}, format="json").status_code == 400


def test_another_companys_role_cannot_be_given(tenant_a, tenant_b, login_as):
    theirs = create(login_as(tenant_b.owner)).json()

    response = login_as(tenant_a.owner).post(
        USERS,
        {"email": "z@acme.test", "name": "Z", "role_id": theirs["id"], "password": PASSWORD},
        format="json",
    )

    assert response.status_code == 400
    assert "role_id" in response.json()["error"]["details"]


def test_hidden_features_are_not_listed_and_kept_when_saving(tenant_a, login_as, settings):
    settings.HIDDEN_FEATURES = ["human_handoff"]
    owner = login_as(tenant_a.owner)

    keys = [p["key"] for p in owner.get(PERMISSIONS).json()["items"]]
    assert not any(key.startswith("handoff.") for key in keys)
    owner.patch(f"{ROLES}/agent", {"permissions": ["branding.view"]}, format="json")

    with tenant_transaction(tenant_a.tenant.id):
        saved = set(Role.objects.get(builtin="agent").permissions)
    # the specialist's handoff rights stay although they were not shown
    assert {"handoff.view", "handoff.reply", "handoff.specialist"} <= saved
    assert "conversations.view" not in saved


def test_a_created_role_can_be_a_specialist(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    role = create(
        owner,
        name="Support",
        permissions=["handoff.view", "handoff.reply", "handoff.specialist"],
    ).json()
    support = teammate_with(tenant_a, owner, role["id"])

    response = owner.post(
        "/v1/query-types",
        {"name": "Tech", "description": "Technical", "specialist_ids": [str(support.id)]},
        format="json",
    )

    assert response.status_code == 201, response.content
    assert (
        login_as(support)
        .put("/v1/auth/me/availability", {"available": True}, format="json")
        .status_code
        == 200
    )


def test_role_changes_are_audited(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    role = create(owner).json()
    owner.patch(f"{ROLES}/{role['id']}", {"permissions": ["knowledge.view"]}, format="json")

    logs = owner.get("/v1/audit-logs").json()["items"]

    actions = [log["action"] for log in logs]
    assert "role.created" in actions and "role.updated" in actions
    updated = next(log for log in logs if log["action"] == "role.updated")
    assert updated["metadata"]["permissions_before"] == ["knowledge.view", "analytics.view"]
    assert updated["metadata"]["permissions_after"] == ["knowledge.view"]
