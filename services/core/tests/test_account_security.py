"""Passwords and accounts (decision 0029): password rules, temporary passwords that must be
changed, change password, profile name, an owner/admin resetting or reactivating a teammate,
and forgot password by email."""

import re
from urllib.parse import parse_qs, urlparse

import pytest
from django.core import mail
from django.core.cache import cache

from accounts.models import RefreshToken, User
from accounts.tokens import issue_token_pair as _issue
from audit.models import AuditEvent
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import PASSWORD

pytestmark = pytest.mark.django_db

ME = "/v1/auth/me"
LOGIN = "/v1/auth/login"
CHANGE = "/v1/auth/change-password"
FORGOT = "/v1/auth/forgot-password"
RESET = "/v1/auth/reset-password"
USERS = "/v1/users"
NEW = "Fresh#Start2026"


@pytest.fixture(autouse=True)
def _empty_rate_limits():
    cache.clear()
    yield
    cache.clear()


def issue_token_pair(user):
    with tenant_transaction(user.tenant_id):
        return _issue(user)


def reload(user) -> User:
    with tenant_transaction(user.tenant_id):
        return User.objects.get(id=user.id)


def open_tokens(user) -> int:
    with tenant_transaction(user.tenant_id):
        return RefreshToken.objects.filter(user=user, revoked_at__isnull=True).count()


def actions(tenant) -> list[str]:
    with tenant_transaction(tenant.tenant.id):
        return list(AuditEvent.objects.values_list("action", flat=True))


def set_must_change(user, value=True):
    with tenant_transaction(user.tenant_id):
        User.objects.filter(id=user.id).update(must_change_password=value)


def errors(response) -> dict:
    return response.json()["error"]["details"]


# ---------------------------------------------------------------------
# Password rules
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("password", "missing"),
    [
        ("lowercase#only42", "uppercase"),
        ("UPPERCASE#ONLY42", "lowercase"),
        ("No-Numbers-Here", "number"),
        ("NoSymbols2026x", "symbol"),
    ],
)
def test_a_password_needs_upper_lower_number_and_symbol(tenant_a, login_as, password, missing):
    response = login_as(tenant_a.owner).post(
        USERS,
        {"email": "new@acme.test", "name": "New One", "role": "agent", "password": password},
        format="json",
    )

    assert response.status_code == 400
    assert missing in " ".join(errors(response)["password"])


def test_8_characters_with_every_kind_is_enough(tenant_a, login_as):
    response = login_as(tenant_a.owner).post(
        USERS,
        {"email": "new@acme.test", "name": "New One", "role": "agent", "password": "Ab#45678"},
        format="json",
    )

    assert response.status_code == 201, response.content


def test_7_characters_are_too_short(api):
    response = api.post(
        "/v1/auth/register",
        {"company_name": "Beta", "name": "Bea", "email": "bea@beta.test", "password": "Ab#4567"},
        format="json",
    )

    assert response.status_code == 400
    assert "password" in errors(response)


# ---------------------------------------------------------------------
# A temporary password must be changed first
# ---------------------------------------------------------------------
def test_a_new_teammate_must_choose_their_own_password(tenant_a, login_as, api):
    created = login_as(tenant_a.owner).post(
        USERS,
        {"email": "ravi@acme.test", "name": "Ravi", "role": "agent", "password": "Temp#Pass42"},
        format="json",
    )
    assert created.json()["must_change_password"] is True

    login = api.post(LOGIN, {"email": "ravi@acme.test", "password": "Temp#Pass42"}, format="json")

    assert login.status_code == 200
    assert login.json()["user"]["must_change_password"] is True


def test_until_then_only_me_change_password_and_logout_work(tenant_a, login_as):
    user = tenant_a.agent
    set_must_change(user)
    client = login_as(user)

    assert client.get(ME).status_code == 200
    blocked = client.get("/v1/tickets")
    assert blocked.status_code == 403
    assert blocked.json()["error"]["message"] == "Choose your own password first."
    assert client.patch(ME, {"name": "X"}, format="json").status_code == 403
    assert client.post("/v1/auth/logout", {"refresh": "x"}, format="json").status_code == 400


def test_changing_the_password_clears_the_flag_and_logs_out_other_logins(tenant_a, login_as):
    user = tenant_a.agent
    set_must_change(user)
    issue_token_pair(user)  # another browser
    issue_token_pair(user)

    response = login_as(user).post(
        CHANGE, {"current_password": PASSWORD, "new_password": NEW}, format="json"
    )

    assert response.status_code == 200, response.content
    body = response.json()
    assert body["access"] and body["refresh"]
    assert body["user"]["must_change_password"] is False
    fresh = reload(user)
    assert fresh.check_password(NEW) and not fresh.must_change_password
    assert open_tokens(user) == 1  # only this login's new token
    assert login_as(user).get("/v1/tickets").status_code == 200
    assert "auth.password_changed" in actions(tenant_a)


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"current_password": "Wrong#Pass1", "new_password": NEW}, "current_password"),
        ({"current_password": PASSWORD, "new_password": PASSWORD}, "new_password"),
        ({"current_password": PASSWORD, "new_password": "weakpassword"}, "new_password"),
        ({"current_password": PASSWORD, "new_password": "Acme#Agent1"}, "new_password"),
    ],
)
def test_change_password_refusals(tenant_a, login_as, body, field):
    response = login_as(tenant_a.agent).post(CHANGE, body, format="json")

    assert response.status_code == 400
    assert field in errors(response)
    assert reload(tenant_a.agent).check_password(PASSWORD)


# ---------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------
def test_anyone_can_change_their_own_name(tenant_a, login_as):
    response = login_as(tenant_a.users["viewer"]).patch(ME, {"name": "Vee"}, format="json")

    assert response.status_code == 200
    assert response.json()["name"] == "Vee"
    assert reload(tenant_a.users["viewer"]).name == "Vee"


def test_the_profile_cannot_change_role_or_email(tenant_a, login_as):
    viewer = tenant_a.users["viewer"]

    login_as(viewer).patch(
        ME, {"name": "Vee", "role": "owner", "email": "x@evil.test"}, format="json"
    )

    fresh = reload(viewer)
    assert (fresh.role, fresh.email) == ("viewer", viewer.email)


# ---------------------------------------------------------------------
# An owner/admin resets a teammate's password
# ---------------------------------------------------------------------
def test_an_admin_sets_a_temporary_password(tenant_a, login_as):
    agent = tenant_a.agent
    issue_token_pair(agent)

    response = login_as(tenant_a.users["admin"]).post(
        f"{USERS}/{agent.id}/reset-password", {"password": "Temp#Pass42"}, format="json"
    )

    assert response.status_code == 204
    fresh = reload(agent)
    assert fresh.check_password("Temp#Pass42") and fresh.must_change_password
    assert open_tokens(agent) == 0  # logged out everywhere
    assert "user.password_reset" in actions(tenant_a)


def test_only_an_owner_resets_an_owner(tenant_a, login_as):
    response = login_as(tenant_a.users["admin"]).post(
        f"{USERS}/{tenant_a.owner.id}/reset-password", {"password": "Temp#Pass42"}, format="json"
    )

    assert response.status_code == 403
    assert reload(tenant_a.owner).check_password(PASSWORD)


def test_not_your_own_password_this_way(tenant_a, login_as):
    owner = tenant_a.owner

    response = login_as(owner).post(
        f"{USERS}/{owner.id}/reset-password", {"password": "Temp#Pass42"}, format="json"
    )

    assert response.status_code == 409


def test_the_temporary_password_follows_the_rules(tenant_a, login_as):
    response = login_as(tenant_a.owner).post(
        f"{USERS}/{tenant_a.agent.id}/reset-password", {"password": "password"}, format="json"
    )

    assert response.status_code == 400


def test_another_companys_user_is_not_found(tenant_a, tenant_b, login_as):
    theirs = tenant_b.agent

    reset = login_as(tenant_a.owner).post(
        f"{USERS}/{theirs.id}/reset-password", {"password": "Temp#Pass42"}, format="json"
    )
    reactivate = login_as(tenant_a.owner).post(f"{USERS}/{theirs.id}/reactivate")

    assert reset.status_code == 404
    assert reactivate.status_code == 404
    assert reload(theirs).check_password(PASSWORD)


# ---------------------------------------------------------------------
# Reactivate
# ---------------------------------------------------------------------
def test_a_deactivated_teammate_can_be_reactivated_with_the_same_role(tenant_a, login_as, api):
    owner = login_as(tenant_a.owner)
    editor = tenant_a.users["knowledge_editor"]
    owner.delete(f"{USERS}/{editor.id}")
    assert (
        api.post(LOGIN, {"email": editor.email, "password": PASSWORD}, format="json").status_code
        == 401
    )

    response = owner.post(f"{USERS}/{editor.id}/reactivate")

    assert response.status_code == 200
    assert (response.json()["is_active"], response.json()["role"]) == (True, "knowledge_editor")
    assert (
        api.post(LOGIN, {"email": editor.email, "password": PASSWORD}, format="json").status_code
        == 200
    )
    assert "user.reactivated" in actions(tenant_a)


def test_only_an_owner_reactivates_an_owner(tenant_a, login_as):
    second_owner = tenant_a.users.get("owner2") or tenant_a.owner
    with tenant_transaction(tenant_a.tenant.id):
        User.objects.filter(id=second_owner.id).update(is_active=False)

    response = login_as(tenant_a.users["admin"]).post(f"{USERS}/{second_owner.id}/reactivate")

    assert response.status_code == 403
    assert reload(second_owner).is_active is False


def test_reactivating_an_active_user_changes_nothing(tenant_a, login_as):
    response = login_as(tenant_a.owner).post(f"{USERS}/{tenant_a.agent.id}/reactivate")

    assert response.status_code == 200
    assert "user.reactivated" not in actions(tenant_a)


# ---------------------------------------------------------------------
# Forgot password
# ---------------------------------------------------------------------
def ask_for_link(api, email, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        return api.post(FORGOT, {"email": email}, format="json")


def link_parts() -> dict:
    [message] = mail.outbox
    link = re.search(r"http\S+", message.body).group(0)
    query = parse_qs(urlparse(link).query)
    return {"link": link, "uid": query["uid"][0], "token": query["token"][0]}


def test_the_same_answer_for_known_and_unknown_emails(
    tenant_a, api, django_capture_on_commit_callbacks
):
    known = ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)
    unknown = ask_for_link(api, "nobody@nowhere.test", django_capture_on_commit_callbacks)

    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    assert len(mail.outbox) == 1  # only the real account gets an email


def test_the_email_has_a_link_to_the_dashboard(
    tenant_a, api, settings, django_capture_on_commit_callbacks
):
    settings.DASHBOARD_URL = "https://dash.example.test"

    ask_for_link(api, tenant_a.agent.email.upper(), django_capture_on_commit_callbacks)

    [message] = mail.outbox
    assert message.to == [tenant_a.agent.email]
    assert message.subject == "Reset your Nexora.AI password"
    assert link_parts()["link"].startswith("https://dash.example.test/reset-password?uid=")
    assert "auth.password_reset_requested" in actions(tenant_a)


def test_a_deactivated_user_gets_no_email(
    tenant_a, login_as, api, django_capture_on_commit_callbacks
):
    login_as(tenant_a.owner).delete(f"{USERS}/{tenant_a.agent.id}")

    response = ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)

    assert response.status_code == 202
    assert mail.outbox == []


def test_at_most_3_emails_per_address_per_hour(tenant_a, api, django_capture_on_commit_callbacks):
    for _ in range(5):
        response = ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)
        assert response.status_code == 202

    assert len(mail.outbox) == 3


def test_too_many_requests_from_one_address_are_refused(api, django_capture_on_commit_callbacks):
    answers = [
        ask_for_link(api, f"nobody{n}@nowhere.test", django_capture_on_commit_callbacks)
        for n in range(11)
    ]

    assert [a.status_code for a in answers[:10]] == [202] * 10
    assert answers[10].status_code == 429
    assert answers[10].json()["error"]["code"] == "rate_limited"


# ---------------------------------------------------------------------
# Reset password with the link
# ---------------------------------------------------------------------
def reset(api, parts, password=NEW):
    return api.post(
        RESET,
        {"uid": parts["uid"], "token": parts["token"], "new_password": password},
        format="json",
    )


def test_the_link_sets_a_new_password_and_logs_out_everywhere(
    tenant_a, api, django_capture_on_commit_callbacks
):
    agent = tenant_a.agent
    set_must_change(agent)
    issue_token_pair(agent)
    ask_for_link(api, agent.email, django_capture_on_commit_callbacks)

    response = reset(api, link_parts())

    assert response.status_code == 204
    fresh = reload(agent)
    assert fresh.check_password(NEW) and not fresh.must_change_password
    assert open_tokens(agent) == 0
    assert (
        api.post(LOGIN, {"email": agent.email, "password": NEW}, format="json").status_code == 200
    )
    assert "auth.password_reset" in actions(tenant_a)


def test_the_link_works_only_once(tenant_a, api, django_capture_on_commit_callbacks):
    ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)
    parts = link_parts()
    reset(api, parts)

    again = reset(api, parts, password="Second#Try2026")

    assert again.status_code == 400
    assert "token" in errors(again)
    assert reload(tenant_a.agent).check_password(NEW)


def test_an_expired_link_is_refused(tenant_a, api, settings, django_capture_on_commit_callbacks):
    ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)
    settings.PASSWORD_RESET_TIMEOUT = -1  # as if more than an hour went by

    response = reset(api, link_parts())

    assert response.status_code == 400
    assert reload(tenant_a.agent).check_password(PASSWORD)


@pytest.mark.parametrize("change", [{"token": "made-up"}, {"uid": "not-a-uuid"}, {"uid": "0" * 32}])
def test_a_wrong_link_is_refused(tenant_a, api, change, django_capture_on_commit_callbacks):
    ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)
    parts = {**link_parts(), **change}

    response = reset(api, parts)

    assert response.status_code == 400
    assert reload(tenant_a.agent).check_password(PASSWORD)


def test_a_link_for_one_user_cannot_reset_another(
    tenant_a, tenant_b, api, django_capture_on_commit_callbacks
):
    ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)
    parts = {**link_parts(), "uid": str(tenant_b.agent.id)}

    assert reset(api, parts).status_code == 400
    assert reload(tenant_b.agent).check_password(PASSWORD)


def test_the_new_password_follows_the_rules(tenant_a, api, django_capture_on_commit_callbacks):
    ask_for_link(api, tenant_a.agent.email, django_capture_on_commit_callbacks)

    response = reset(api, link_parts(), password="weak")

    assert response.status_code == 400
    assert "new_password" in errors(response)
