"""POST /internal/v1/api-keys/verify (decision 0010): chat, forms and voice ask core whether a
client's API key is valid. Core runs the same checks as for its own key logins (B11)."""

import pytest
from django.utils import timezone

from api_keys.models import ApiKey
from platform_common.tenancy.db import tenant_transaction
from tests.test_api_key_auth import make_key, revoke

URL = "/internal/v1/api-keys/verify"


def verify(client, key, key_type="secret", origin=None):
    body = {"key": key, "type": key_type}
    if origin is not None:
        body["origin"] = origin
    return client.post(URL, body, format="json")


def test_a_valid_secret_key_gives_its_tenant(tenant_a, tenant_b, worker_as):
    api_key, key = make_key(tenant_a)
    make_key(tenant_b)

    response = verify(worker_as(None, "chat-service"), key)

    assert response.status_code == 200
    assert response.json() == {
        "tenant_id": str(tenant_a.tenant.id),
        "api_key_id": str(api_key.id),
        "type": "secret",
    }


def test_a_publishable_key_from_an_allowed_website_is_valid(tenant_a, worker_as):
    api_key, key = make_key(tenant_a, "publishable", domains=["www.acme.in", "localhost"])

    for origin in ["https://www.acme.in", "http://localhost:3001"]:
        response = verify(worker_as(None, "chat-service"), key, "publishable", origin)
        assert response.status_code == 200, origin
        assert response.json()["tenant_id"] == str(tenant_a.tenant.id)


@pytest.mark.parametrize("origin", [None, "", "https://evil.example", "null", "not a url"])
def test_a_publishable_key_from_another_or_no_website_is_forbidden(tenant_a, worker_as, origin):
    _, key = make_key(tenant_a, "publishable", domains=["www.acme.in"])

    response = verify(worker_as(None, "chat-service"), key, "publishable", origin)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


def test_our_chat_page_is_accepted_for_every_publishable_key(tenant_a, worker_as, settings):
    settings.CHAT_PAGE_HOSTS = ["nexora-widget.example", "localhost"]
    _, key = make_key(tenant_a, "publishable", domains=["www.acme.in"])

    for origin in ["https://nexora-widget.example", "http://localhost:3001"]:
        response = verify(worker_as(None, "chat-service"), key, "publishable", origin)
        assert response.status_code == 200, origin
    evil = verify(worker_as(None, "chat-service"), key, "publishable", "https://evil.example")
    assert evil.status_code == 403


def test_without_chat_page_hosts_only_the_companys_websites_count(tenant_a, worker_as, settings):
    settings.CHAT_PAGE_HOSTS = []
    _, key = make_key(tenant_a, "publishable", domains=["www.acme.in"])

    response = verify(worker_as(None, "chat-service"), key, "publishable", "http://localhost:3001")

    assert response.status_code == 403


def test_a_revoked_key_is_refused_at_once(tenant_a, worker_as):
    api_key, key = make_key(tenant_a)
    assert verify(worker_as(None, "forms-service"), key).status_code == 200

    revoke(tenant_a, api_key)

    response = verify(worker_as(None, "forms-service"), key)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


@pytest.mark.parametrize("key", ["", "sk_", "pk_live_nope", "sk_" + "x" * 40, " "])
def test_unknown_or_malformed_keys_are_refused(tenant_a, worker_as, key):
    assert verify(worker_as(None, "chat-service"), key).status_code in (400, 401)


def test_a_key_of_the_other_type_is_refused(tenant_a, worker_as):
    _, secret = make_key(tenant_a, "secret")
    _, publishable = make_key(tenant_a, "publishable", domains=["www.acme.in"])

    as_publishable = verify(
        worker_as(None, "chat-service"), secret, "publishable", "https://www.acme.in"
    )
    as_secret = verify(worker_as(None, "chat-service"), publishable, "secret")
    assert as_publishable.status_code == 401
    assert as_secret.status_code == 401


def test_a_key_of_a_suspended_company_is_refused(tenant_a, worker_as):
    _, key = make_key(tenant_a)
    with tenant_transaction(tenant_a.tenant.id):
        tenant_a.tenant.status = "suspended"
        tenant_a.tenant.save()

    assert verify(worker_as(None, "chat-service"), key).status_code == 401


def test_a_check_counts_as_using_the_key(tenant_a, worker_as):
    api_key, key = make_key(tenant_a)

    verify(worker_as(None, "chat-service"), key)

    with tenant_transaction(tenant_a.tenant.id):
        used = ApiKey.objects.get(id=api_key.id).last_used_at
    assert used is not None and timezone.now() - used < timezone.timedelta(minutes=1)


def test_only_our_services_may_ask(tenant_a, api, login_as):
    _, key = make_key(tenant_a)

    nobody = verify(api, key)
    a_dashboard_user = verify(login_as(tenant_a.owner), key)
    a_client_with_the_key = api.post(
        URL, {"key": key, "type": "secret"}, format="json", HTTP_X_API_KEY=key
    )

    assert nobody.status_code == 401
    assert a_dashboard_user.status_code in (401, 403)
    assert a_client_with_the_key.status_code in (401, 403)


def test_a_service_token_with_a_tenant_still_gets_the_keys_own_tenant(
    tenant_a, tenant_b, worker_as
):
    _, key = make_key(tenant_a)

    # a token for tenant B does not make tenant A's key belong to B
    response = verify(worker_as(tenant_b, "chat-service"), key)

    assert response.status_code == 200
    assert response.json()["tenant_id"] == str(tenant_a.tenant.id)


@pytest.mark.parametrize(
    "body",
    [{}, {"key": "sk_x"}, {"type": "secret"}, {"key": "sk_x", "type": "admin"}],
)
def test_incomplete_requests_are_refused(db, worker_as, body):
    response = worker_as(None, "chat-service").post(URL, body, format="json")

    assert response.status_code == 400
