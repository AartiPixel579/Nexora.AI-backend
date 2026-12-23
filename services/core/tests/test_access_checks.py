"""B29 "Done when": every endpoint checks tenant + role; cross-tenant access fails.

These tests walk EVERY endpoint the code exposes (drf-spectacular's endpoint list), so a
new endpoint is checked automatically - and one that skips the checks fails CI:

1. No endpoint is open by mistake: only a short, named list is public.
2. Every endpoint is covered: public, key-only, internal, or in the role matrix
   (tests/test_roles.py: every role, and no token -> 401).
3. Internal endpoints accept only service tokens, and only with a tenant.
4. Cross-tenant: for every {id} endpoint, a company's owner (and its secret API key)
   gets 404 for another company's object, and nothing is done to it.
"""

import uuid

import pytest
from drf_spectacular.generators import EndpointEnumerator
from rest_framework.permissions import AllowAny

from audit.models import AuditEvent
from platform_common.tenancy.db import tenant_transaction
from tests.test_api_key_auth import make_key
from tests.test_roles import ENDPOINTS as ROLE_MATRIX
from tests.test_roles import fill, target_id

pytestmark = pytest.mark.django_db

# Open without a login, on purpose
PUBLIC = {
    ("post", "/v1/auth/register"),
    ("post", "/v1/auth/login"),
    ("post", "/v1/auth/refresh"),
    # Forgot password: whoever forgot it has no login (decision 0029; rate-limited, same answer
    # for every email, the reset link is a one-time token)
    ("post", "/v1/auth/forgot-password"),
    ("post", "/v1/auth/reset-password"),
    # API docs: 404 unless API_DOCS_ENABLED=true (never in production)
    ("get", "/v1/docs/"),
    ("get", "/v1/schema/"),
}
# For the website widget: a publishable key from an allowed website, no user
KEY_ONLY = {("get", "/v1/widget/config")}


def code_endpoints() -> dict[tuple[str, str], type]:
    """(method, path) -> view class, for every endpoint in the code."""
    return {
        (method.lower(), path): callback.cls
        for path, _regex, method, callback in EndpointEnumerator().get_api_endpoints()
    }


ENDPOINTS = code_endpoints()
INTERNAL = sorted(key for key in ENDPOINTS if key[1].startswith("/internal/"))
# Internal endpoints where the tenant comes from the request itself, not from the service
# token (decision 0010: the API key tells which company it is). Tested in their own files.
TENANT_FROM_REQUEST = {("post", "/internal/v1/api-keys/verify")}
INTERNAL_WITH_TENANT = [key for key in INTERNAL if key not in TENANT_FROM_REQUEST]
ID_ENDPOINTS = sorted(key for key in ROLE_MATRIX if "{id}" in key[1])


# ---------------------------------------------------------------------
# 1 + 2. Nothing open by mistake, nothing unchecked
# ---------------------------------------------------------------------
def test_only_the_public_list_is_open_without_a_login():
    open_views = {
        key
        for key, view in ENDPOINTS.items()
        if not view.permission_classes or AllowAny in view.permission_classes
    }

    assert open_views == PUBLIC, (
        "These endpoints need no login. If that is on purpose, add them to PUBLIC "
        f"(and say why); otherwise give them a permission: {sorted(open_views - PUBLIC)}"
    )


def test_every_endpoint_is_covered_by_an_access_test():
    covered = PUBLIC | KEY_ONLY | set(INTERNAL) | set(ROLE_MATRIX)

    unchecked = sorted(set(ENDPOINTS) - covered)

    assert not unchecked, (
        f"Add these endpoints to ENDPOINTS in tests/test_roles.py: {unchecked}. "
        "Then every role and the no-token case are tested for them."
    )


def test_the_lists_here_only_name_real_endpoints():
    listed = PUBLIC | KEY_ONLY | set(ROLE_MATRIX)

    assert listed <= set(ENDPOINTS), sorted(listed - set(ENDPOINTS))


def test_public_auth_endpoints_still_ask_for_credentials(api):
    # Open, but each one needs a valid password or refresh token
    assert api.post("/v1/auth/login", {}, format="json").status_code == 400
    assert api.post("/v1/auth/refresh", {"refresh": "nope"}, format="json").status_code == 401


def test_the_widget_config_needs_a_publishable_key(api, login_as, tenant_a):
    assert api.get("/v1/widget/config").status_code == 401
    assert login_as(tenant_a.owner).get("/v1/widget/config").status_code == 401


# ---------------------------------------------------------------------
# 3. Internal endpoints: service tokens only (with a tenant, except TENANT_FROM_REQUEST)
# ---------------------------------------------------------------------
def internal_call(client, method, path):
    url = path.replace("{id}", str(uuid.uuid4()))
    return getattr(client, method)(url, {}, format="json")


@pytest.mark.parametrize("endpoint", INTERNAL, ids=lambda e: f"{e[0]} {e[1]}")
def test_internal_endpoints_refuse_users_and_anonymous_callers(api, login_as, tenant_a, endpoint):
    method, path = endpoint

    assert internal_call(api, method, path).status_code == 401
    assert internal_call(login_as(tenant_a.owner), method, path).status_code == 401


@pytest.mark.parametrize("endpoint", INTERNAL_WITH_TENANT, ids=lambda e: f"{e[0]} {e[1]}")
def test_internal_endpoints_need_a_tenant_in_the_service_token(worker_as, endpoint):
    method, path = endpoint
    # A token from a service that is allowed on every internal endpoint, but no tenant
    for service in ("ingestion-worker", "chat-service"):
        response = internal_call(worker_as(None, service=service), method, path)

        assert response.status_code == 403, (service, response.content)


# ---------------------------------------------------------------------
# 4. Cross-tenant: another company's objects are "not found"
# ---------------------------------------------------------------------
def audit_count(tenant) -> int:
    with tenant_transaction(tenant.tenant.id):
        return AuditEvent.objects.count()


@pytest.mark.parametrize("endpoint", ID_ENDPOINTS, ids=lambda e: f"{e[0]} {e[1]}")
def test_another_companys_object_is_not_found(login_as, tenant_a, tenant_b, endpoint):
    method, path = endpoint
    url = fill(path, tenant_b)  # an object of tenant B, of the right kind
    before = audit_count(tenant_b)

    client = login_as(tenant_a.owner)
    response = getattr(client, method)(url, ROLE_MATRIX[endpoint](tenant_a) or None, format="json")

    assert response.status_code == 404, response.content
    # Every change is audited (test_audit.py), so no new event = nothing was done
    assert audit_count(tenant_b) == before


def test_a_secret_key_cannot_reach_another_companys_source(api, tenant_a, tenant_b):
    _, key = make_key(tenant_a)
    theirs = target_id("/v1/knowledge-sources/{id}", tenant_b)

    api.credentials(HTTP_X_API_KEY=key)
    response = api.get(f"/v1/knowledge-sources/{theirs}")

    assert response.status_code == 404
