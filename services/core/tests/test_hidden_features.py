"""Decision 0031: HIDDEN_FEATURES switches unfinished features off for every company."""

import pytest
from django.core.exceptions import ImproperlyConfigured

from platform_common.tenancy.db import tenant_transaction
from tenant_settings import services
from tenant_settings.models import TenantSettingsVersion
from tests.conftest import make_candidate

ALL = ["agent_role", "forms", "human_handoff", "learned_answers", "viewer_role"]
SETTINGS = "/v1/tenant/settings"
CANDIDATES = "/v1/knowledge-candidates"
NEW_PASSWORD = "Temporary#Pass42"


@pytest.fixture
def hide(settings):
    def _hide(*names):
        settings.HIDDEN_FEATURES = sorted(names)

    return _hide


def new_teammate(client, role, email="new@acme.test"):
    return client.post(
        "/v1/users",
        {"email": email, "name": "New", "role": role, "password": NEW_PASSWORD},
        format="json",
    )


def save_flags(tenant_a, **flags):
    with tenant_transaction(tenant_a.tenant.id):
        row = services.current(tenant_a.tenant)
        stored = TenantSettingsVersion.objects.get(pk=row.pk)
        stored.settings = {
            **stored.settings,
            "enabled_features": {**stored.settings["enabled_features"], **flags},
        }
        stored.save(update_fields=["settings"])


# ---------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------
def test_nothing_is_hidden_by_default(tenant_a, login_as):
    assert login_as(tenant_a.owner).get("/v1/auth/me").json()["hidden_features"] == []


def test_the_dashboard_gets_the_hidden_list(tenant_a, login_as, hide):
    hide(*ALL)
    for role in ("owner", "knowledge_editor"):
        me = login_as(tenant_a.users[role]).get("/v1/auth/me").json()
        assert me["hidden_features"] == ALL


def test_an_unknown_name_stops_the_service(monkeypatch):
    import importlib

    import config.settings

    monkeypatch.setenv("HIDDEN_FEATURES", "forms,voice")
    with pytest.raises(ImproperlyConfigured, match="unknown voice"):
        importlib.reload(config.settings)
    monkeypatch.setenv("HIDDEN_FEATURES", "")
    importlib.reload(config.settings)


# ---------------------------------------------------------------------
# Learned answers
# ---------------------------------------------------------------------
def test_hidden_learned_answers_do_not_exist(tenant_a, login_as, hide):
    candidate = make_candidate(tenant_a)
    owner = login_as(tenant_a.owner)
    assert owner.get(CANDIDATES).status_code == 200

    hide("learned_answers")

    assert owner.get(CANDIDATES).status_code == 404
    assert owner.get(f"{CANDIDATES}/{candidate.id}").status_code == 404
    assert owner.post(f"{CANDIDATES}/{candidate.id}/approve", {}, format="json").status_code == 404
    assert login_as(tenant_a.users["viewer"]).get(CANDIDATES).status_code == 404


def test_hidden_learned_answers_are_not_in_the_bell(tenant_a, login_as, hide):
    make_candidate(tenant_a)
    # learned answers wait for an owner or admin (0013 update)
    admin = login_as(tenant_a.users["admin"])
    assert admin.get("/v1/notifications").json()["count"] == 1

    hide("learned_answers")

    assert admin.get("/v1/notifications").json()["count"] == 0


# ---------------------------------------------------------------------
# Chatbot features: shown as off, the company's choice is kept
# ---------------------------------------------------------------------
def test_hidden_features_are_off_for_the_chatbot(tenant_a, login_as, hide):
    save_flags(tenant_a, forms=True, human_handoff=True, learning=True, voice=True)
    hide("forms", "human_handoff", "learned_answers")

    flags = login_as(tenant_a.owner).get(SETTINGS).json()["enabled_features"]

    assert flags == {"voice": True, "forms": False, "human_handoff": False, "learning": False}
    with tenant_transaction(tenant_a.tenant.id):
        internal = services.current(tenant_a.tenant).settings["enabled_features"]
    assert internal["human_handoff"] is False


def test_the_saved_choice_comes_back_when_shown_again(tenant_a, login_as, hide):
    save_flags(tenant_a, human_handoff=True)
    owner = login_as(tenant_a.owner)
    hide("human_handoff")

    saved = owner.patch(
        SETTINGS, {"expected_version": 1, "chatbot_name": "Demo bot"}, format="json"
    ).json()
    assert saved["enabled_features"]["human_handoff"] is False

    hide()
    assert owner.get(SETTINGS).json()["enabled_features"]["human_handoff"] is True


# ---------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------
@pytest.mark.parametrize(("feature", "role"), [("agent_role", "agent"), ("viewer_role", "viewer")])
def test_a_hidden_role_cannot_be_given(tenant_a, login_as, hide, feature, role):
    owner = login_as(tenant_a.owner)
    hide(feature)

    added = new_teammate(owner, role)
    changed = owner.patch(
        f"/v1/users/{tenant_a.users['knowledge_editor'].id}", {"role": role}, format="json"
    )

    for response in (added, changed):
        assert response.status_code == 400
        assert response.json()["error"]["details"]["role"] == ["This role is not available yet."]


def test_other_roles_still_work_and_existing_agents_keep_theirs(tenant_a, login_as, hide):
    owner = login_as(tenant_a.owner)
    hide("agent_role", "viewer_role")

    assert new_teammate(owner, "knowledge_editor").status_code == 201
    agent = tenant_a.users["agent"]
    renamed = owner.patch(f"/v1/users/{agent.id}", {"name": "Still an agent"}, format="json")
    assert renamed.status_code == 200
    assert renamed.json()["role"] == "agent"
