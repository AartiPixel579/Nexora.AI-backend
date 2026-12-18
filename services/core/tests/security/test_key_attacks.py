"""B33 security tests: misusing API keys.

A publishable key (pk_) sits in a public web page, so anyone can copy it; a secret key
(sk_) gives a company's server access to its knowledge. Every test passes only if the
attack fails.
"""

import secrets

import pytest
from django.db import connection

from platform_common.tenancy.db import tenant_transaction
from tenants.models import Tenant
from tests.conftest import make_source
from tests.test_api_key_auth import make_key, revoke

pytestmark = [pytest.mark.django_db, pytest.mark.security]

SHOP = "shop.example.com"
SOURCES = "/v1/knowledge-sources"
WIDGET = "/v1/widget/config"


def with_secret(api, key):
    api.credentials(HTTP_X_API_KEY=key)
    return api


def with_publishable(api, key, origin=f"https://{SHOP}"):
    headers = {"HTTP_X_PUBLISHABLE_KEY": key}
    if origin is not None:
        headers["HTTP_ORIGIN"] = origin
    api.credentials(**headers)
    return api


# ---------------------------------------------------------------------
# The wrong kind of key
# ---------------------------------------------------------------------
def test_a_publishable_key_is_not_a_secret_key(tenant_a, api):
    _, pk = make_key(tenant_a, key_type="publishable", domains=[SHOP])

    assert with_secret(api, pk).get(SOURCES).status_code == 401


def test_a_secret_key_is_not_a_publishable_key(tenant_a, api):
    _, sk = make_key(tenant_a)

    assert with_publishable(api, sk).get(WIDGET).status_code == 401


def test_a_publishable_key_cannot_read_knowledge(tenant_a, api):
    _, pk = make_key(tenant_a, key_type="publishable", domains=[SHOP])

    assert with_publishable(api, pk).get(SOURCES).status_code == 401


@pytest.mark.parametrize(
    "method, url",
    [
        ("get", "/v1/users"),
        ("get", "/v1/api-keys"),
        ("get", "/v1/audit-logs"),
        ("get", "/v1/tickets"),
        ("patch", "/v1/tenant/settings"),
    ],
)
def test_a_secret_key_cannot_do_what_only_people_may_do(tenant_a, api, method, url):
    _, sk = make_key(tenant_a)

    response = getattr(with_secret(api, sk), method)(url, {}, format="json")

    assert response.status_code == 401


def test_a_secret_key_cannot_approve_knowledge(tenant_a, api):
    source = make_source(tenant_a)
    _, sk = make_key(tenant_a)

    response = with_secret(api, sk).post(f"{SOURCES}/{source.id}/approve")

    assert response.status_code == 401


# ---------------------------------------------------------------------
# The publishable key from the wrong website
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "origin",
    [
        None,  # no Origin at all (e.g. a script, not a browser)
        "https://evil.example",
        f"https://{SHOP}.evil.example",  # the allowed name as a prefix
        f"https://evil.example/{SHOP}",  # ... or inside the path
        f"https://evil{SHOP}",
        "null",  # sandboxed iframes and local files send "null"
    ],
    ids=["none", "other-site", "prefix", "in-path", "glued", "null"],
)
def test_a_copied_publishable_key_fails_on_another_website(tenant_a, api, origin):
    _, pk = make_key(tenant_a, key_type="publishable", domains=[SHOP])

    response = with_publishable(api, pk, origin=origin).get(WIDGET)

    assert response.status_code == 403


def test_the_allowed_website_works(tenant_a, api):
    _, pk = make_key(tenant_a, key_type="publishable", domains=[SHOP])

    assert with_publishable(api, pk).get(WIDGET).status_code == 200


# ---------------------------------------------------------------------
# Keys that should be dead, made up, or mangled
# ---------------------------------------------------------------------
def test_a_revoked_key_is_refused(tenant_a, api):
    api_key, sk = make_key(tenant_a)
    revoke(tenant_a, api_key)

    assert with_secret(api, sk).get(SOURCES).status_code == 401


def test_the_old_key_stops_working_after_rotation(tenant_a, api, login_as):
    api_key, old = make_key(tenant_a)

    new = login_as(tenant_a.owner).post(f"/v1/api-keys/{api_key.id}/rotate").json()["key"]

    assert with_secret(api, old).get(SOURCES).status_code == 401
    assert with_secret(api, new).get(SOURCES).status_code == 200


def test_a_suspended_companys_keys_are_refused(tenant_a, api):
    _, sk = make_key(tenant_a)
    with tenant_transaction(tenant_a.tenant.id):
        Tenant.objects.filter(id=tenant_a.tenant.id).update(status=Tenant.Status.SUSPENDED)

    assert with_secret(api, sk).get(SOURCES).status_code == 401


@pytest.mark.parametrize(
    "key",
    [
        "sk_" + secrets.token_urlsafe(32),  # well formed, but never issued
        "sk_",
        "sk_" + "A" * 5000,
        "pk_live_123",
        "' OR 1=1 --",
        "sk_\x00abc",
    ],
    ids=["guessed", "empty", "huge", "other-prefix", "sql", "null-byte"],
)
def test_made_up_keys_are_refused(tenant_a, api, key):
    api.credentials(HTTP_X_API_KEY=key)

    assert api.get(SOURCES).status_code == 401


def test_a_key_differing_in_one_character_is_refused(tenant_a, api):
    _, sk = make_key(tenant_a)
    last = sk[-1]
    changed = sk[:-1] + ("A" if last != "A" else "B")

    assert with_secret(api, changed).get(SOURCES).status_code == 401


# ---------------------------------------------------------------------
# The full key is shown once and never stored
# ---------------------------------------------------------------------
def test_the_full_key_is_never_shown_again(tenant_a, login_as):
    owner = login_as(tenant_a.owner)
    created = owner.post("/v1/api-keys", {"type": "secret", "name": "CRM"}, format="json")
    full_key = created.json()["key"]

    listed = owner.get("/v1/api-keys")
    changed = owner.patch(
        f"/v1/api-keys/{created.json()['api_key']['id']}", {"name": "CRM 2"}, format="json"
    )

    for response in (listed, changed):
        assert full_key not in response.content.decode()
        assert full_key[-12:] not in response.content.decode()


def test_the_full_key_is_not_stored_in_the_database(tenant_a, login_as):
    created = login_as(tenant_a.owner).post(
        "/v1/api-keys", {"type": "secret", "name": "CRM"}, format="json"
    )
    full_key = created.json()["key"]

    with tenant_transaction(tenant_a.tenant.id), connection.cursor() as cursor:
        for table in ("api_keys", "api_key_directory"):
            cursor.execute(
                f"SELECT count(*) FROM {table} t WHERE t::text LIKE %s", [f"%{full_key}%"]
            )
            assert cursor.fetchone()[0] == 0, f"the full key is stored in {table}"


# ---------------------------------------------------------------------
# The internal key check for other services (decision 0010)
# ---------------------------------------------------------------------
VERIFY = "/internal/v1/api-keys/verify"


@pytest.mark.security
def test_the_service_key_check_gives_no_hint_which_keys_exist(tenant_a, worker_as):
    """Unknown, revoked and wrong-type keys all get the same answer, so the endpoint cannot
    be used to find out whether a key exists."""
    api_key, real = make_key(tenant_a)
    _, publishable = make_key(tenant_a, "publishable", domains=[SHOP])
    revoked_key, revoked = make_key(tenant_a, name="old")
    revoke(tenant_a, revoked_key)
    chat = worker_as(None, "chat-service")

    answers = [
        chat.post(VERIFY, {"key": key, "type": "secret"}, format="json")
        for key in ["sk_" + secrets.token_urlsafe(32), revoked, publishable]
    ]

    assert {answer.status_code for answer in answers} == {401}
    assert len({answer.json()["error"]["message"] for answer in answers}) == 1
    # and a valid answer carries only ids, never the key or its hash
    valid = chat.post(VERIFY, {"key": real, "type": "secret"}, format="json").json()
    assert set(valid) == {"tenant_id", "api_key_id", "type"}


@pytest.mark.security
def test_a_client_cannot_call_the_service_key_check_with_its_own_key(tenant_a, api):
    _, key = make_key(tenant_a)

    response = api.post(VERIFY, {"key": key, "type": "secret"}, format="json", HTTP_X_API_KEY=key)

    assert response.status_code == 401


@pytest.mark.security
def test_our_chat_page_does_not_open_revoked_or_secret_keys(tenant_a, worker_as, settings):
    """Trusting our own chat page only skips the website list: every other check still runs."""
    settings.CHAT_PAGE_HOSTS = ["nexora-widget.example"]
    chat = worker_as(None, "chat-service")
    page = "https://nexora-widget.example"
    revoked, revoked_key = make_key(tenant_a, "publishable", ["shop.example.com"])
    revoke(tenant_a, revoked)
    _, secret_key = make_key(tenant_a)

    for key, key_type in [(revoked_key, "publishable"), (secret_key, "publishable")]:
        response = chat.post(
            "/internal/v1/api-keys/verify",
            {"key": key, "type": key_type, "origin": page},
            format="json",
        )
        assert response.status_code == 401, key_type
