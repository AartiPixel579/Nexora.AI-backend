"""B11 "Done when": a request with a valid key is linked to the right tenant; revoked or
wrong-domain keys are refused.

Secret keys are tested on real endpoints that accept them (knowledge sources, B13).
No endpoint in core-service accepts publishable keys yet (the widget config is B12), so
those are tested with a tiny view that only answers "which tenant am I?".
"""

import pytest
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from api_keys.authentication import PublishableKeyAuthentication
from api_keys.keys import create_key
from api_keys.models import ApiKey
from api_keys.permissions import IsPublishableKey
from knowledge.models import KnowledgeSource
from platform_common.tenancy.context import reset_current_tenant
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import make_source

pytestmark = pytest.mark.django_db

SOURCES = "/v1/knowledge-sources"


def make_key(tenant, key_type="secret", domains=(), name="Test key"):
    """(ApiKey, full key) for this tenant, created like POST /v1/api-keys does."""
    with tenant_transaction(tenant.tenant.id):
        return create_key(
            tenant=tenant.tenant,
            key_type=key_type,
            name=name,
            allowed_domains=list(domains),
            created_by=tenant.owner,
        )


def revoke(tenant, api_key):
    with tenant_transaction(tenant.tenant.id):
        ApiKey.objects.filter(id=api_key.id).update(revoked_at=timezone.now())


def error(response) -> dict:
    return response.json()["error"]


# ---------------------------------------------------------------------
# Secret keys (X-API-Key) on knowledge sources
# ---------------------------------------------------------------------
def test_a_secret_key_sees_only_its_own_tenants_sources(api, tenant_a, tenant_b):
    mine = make_source(tenant_a, name="Acme help")
    make_source(tenant_b, name="Globex help")
    _, key = make_key(tenant_a)

    response = api.get(SOURCES, HTTP_X_API_KEY=key)

    assert response.status_code == 200, response.content
    assert [item["id"] for item in response.json()["items"]] == [str(mine.id)]


def test_a_secret_key_adds_a_source_to_its_own_tenant(api, tenant_a, tenant_b):
    _, key = make_key(tenant_b)

    response = api.post(
        SOURCES,
        {"type": "url", "name": "Docs", "url": "https://globex.example/docs"},
        format="json",
        HTTP_X_API_KEY=key,
    )

    assert response.status_code == 201, response.content
    assert response.json()["status"] == "pending"  # still needs a person to approve
    assert response.json()["created_by"] is None  # a key, not a person
    with tenant_transaction(tenant_b.tenant.id):
        assert KnowledgeSource.objects.filter(id=response.json()["id"]).exists()


def test_a_secret_key_cannot_see_another_tenants_source(api, tenant_a, tenant_b):
    source_of_b = make_source(tenant_b)
    _, key = make_key(tenant_a)

    response = api.get(f"{SOURCES}/{source_of_b.id}", HTTP_X_API_KEY=key)

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/approve", None),
        ("post", "/reject", {"reason": "No"}),
        ("patch", "", {"name": "Renamed"}),
        ("delete", "", None),
    ],
)
def test_a_secret_key_can_never_approve_change_or_delete(api, tenant_a, method, path, body):
    source = make_source(tenant_a)
    _, key = make_key(tenant_a)

    response = getattr(api, method)(
        f"{SOURCES}/{source.id}{path}", body, format="json", HTTP_X_API_KEY=key
    )

    # approve/reject do not accept keys at all (401); change/delete need a person (403)
    assert response.status_code in (401, 403)


def test_a_revoked_secret_key_is_refused(api, tenant_a):
    api_key, key = make_key(tenant_a)
    revoke(tenant_a, api_key)

    response = api.get(SOURCES, HTTP_X_API_KEY=key)

    assert response.status_code == 401
    assert error(response)["code"] == "not_authenticated"
    assert error(response)["message"] == "Invalid or revoked API key."


@pytest.mark.parametrize(
    "key",
    [
        "sk_" + "x" * 40,  # right shape, but no such key
        "sk_short",
        "pk_" + "x" * 40,  # a publishable key in the secret key header
        "Bearer something",
        "",
    ],
)
def test_unknown_or_malformed_keys_are_refused(api, tenant_a, key):
    response = api.get(SOURCES, HTTP_X_API_KEY=key)

    assert response.status_code == 401


def test_a_real_publishable_key_does_not_work_as_a_secret_key(api, tenant_a):
    _, key = make_key(tenant_a, "publishable", ["shop.example.com"])

    response = api.get(SOURCES, HTTP_X_API_KEY=key)

    assert response.status_code == 401


def test_a_key_of_a_suspended_company_is_refused(api, tenant_a):
    _, key = make_key(tenant_a)
    with tenant_transaction(tenant_a.tenant.id):
        tenant_a.tenant.status = "suspended"
        tenant_a.tenant.save()

    assert api.get(SOURCES, HTTP_X_API_KEY=key).status_code == 401


def test_using_a_key_records_when_it_was_last_used(api, tenant_a):
    api_key, key = make_key(tenant_a)

    api.get(SOURCES, HTTP_X_API_KEY=key)

    with tenant_transaction(tenant_a.tenant.id):
        assert ApiKey.objects.get(id=api_key.id).last_used_at is not None


# ---------------------------------------------------------------------
# Publishable keys (X-Publishable-Key + the browser's Origin)
# ---------------------------------------------------------------------
class WhoAmI(APIView):
    """Like the widget's endpoints will be: publishable key + allowed website."""

    authentication_classes = [PublishableKeyAuthentication]
    permission_classes = [IsPublishableKey]

    def get(self, request):
        return Response({"tenant_id": str(request.user.tenant_id)})


def call_widget(key, origin=None):
    headers = {"HTTP_X_PUBLISHABLE_KEY": key}
    if origin is not None:
        headers["HTTP_ORIGIN"] = origin
    request = APIRequestFactory().get("/v1/widget/test", **headers)
    try:
        response = WhoAmI.as_view()(request)
        response.render()
        return response
    finally:
        reset_current_tenant()  # what the middleware does after every request


@pytest.mark.parametrize(
    "origin",
    ["https://shop.example.com", "https://SHOP.example.com", "http://shop.example.com:8080"],
)
def test_a_publishable_key_from_an_allowed_website_is_linked_to_its_tenant(
    tenant_a, tenant_b, origin
):
    _, key = make_key(tenant_b, "publishable", ["shop.example.com"])

    response = call_widget(key, origin)

    assert response.status_code == 200, response.data
    assert response.data == {"tenant_id": str(tenant_b.tenant.id)}


@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example.com",
        "https://shop.example.com.evil.com",  # looks similar, is another website
        "https://example.com",  # the parent domain is not the same website
        "null",  # e.g. a local file or a sandboxed frame
        "not a url",
        None,  # no Origin at all (not a browser)
    ],
)
def test_a_publishable_key_from_another_website_is_refused(tenant_a, origin):
    _, key = make_key(tenant_a, "publishable", ["shop.example.com"])

    response = call_widget(key, origin)

    assert response.status_code == 403


def test_a_publishable_key_without_allowed_domains_works_nowhere(tenant_a):
    _, key = make_key(tenant_a, "publishable", [])

    assert call_widget(key, "https://shop.example.com").status_code == 403


def test_a_revoked_publishable_key_is_refused(tenant_a):
    api_key, key = make_key(tenant_a, "publishable", ["shop.example.com"])
    revoke(tenant_a, api_key)

    assert call_widget(key, "https://shop.example.com").status_code == 401


def test_a_secret_key_does_not_work_in_the_widget(tenant_a):
    _, key = make_key(tenant_a)

    assert call_widget(key, "https://shop.example.com").status_code == 401
