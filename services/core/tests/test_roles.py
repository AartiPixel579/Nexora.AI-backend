"""B10 "Done when": each endpoint rejects users without the right role.

The allowed roles are read from the contract's role matrix (x-roles in
docs/openapi/core.yaml), so code and contract cannot drift apart: every
endpoint built so far (B10 users, B11 API keys, B12 settings, B13 knowledge sources,
B22 tickets, B25 knowledge candidates, B29 audit log) is called once by a user of every
role.
  allowed role     -> anything but 401/403
  not allowed role -> 403 permission_denied
  no token         -> 401 not_authenticated
"""

import os
from pathlib import Path

import pytest
import yaml
from django.utils import timezone

from accounts.models import User
from knowledge.models import KnowledgeSourceRequest
from platform_common.tenancy.db import tenant_transaction
from tests.conftest import (
    PASSWORD,
    general_type,
    make_candidate,
    make_query_type,
    make_source,
    make_ticket,
)
from tests.test_api_key_auth import make_key

pytestmark = pytest.mark.django_db

CONTRACT = Path(os.environ.get("CONTRACTS_DIR", "/contracts")) / "core.yaml"
# The fixed roles with their default rights; custom roles: tests/test_owner_roles.py (0033)
ROLES = [role for role in User.Role.values if role != User.Role.CUSTOM]


def target_id(url, tenant):
    """What a {id} call acts on: a pending website source, a pending knowledge candidate,
    an API key, a ticket, or the viewer user. Tickets are assigned to the tenant's agent
    (agents may only act on their own tickets); the one to reopen is resolved."""
    if url.startswith("/v1/tickets/"):
        status = "resolved" if url.endswith("/reopen") else "assigned"
        return make_ticket(tenant, assignee=tenant.agent, status=status).id
    if url.startswith("/v1/query-types/"):
        return make_query_type(tenant, name=f"Type {timezone.now().timestamp()}").id
    if url.startswith("/v1/knowledge-candidates/"):
        return make_candidate(tenant).id
    if url.startswith("/v1/knowledge-sources/"):
        return make_source(tenant).id
    if url.startswith("/v1/api-keys/"):
        return make_key(tenant)[0].id
    return tenant.users["viewer"].id


# The endpoints that need a login, with a request that is valid for them
ENDPOINTS = {
    ("get", "/v1/auth/me"): lambda t: {},
    ("patch", "/v1/auth/me"): lambda t: {"name": "New Name"},
    ("post", "/v1/auth/change-password"): lambda t: {
        "current_password": "wrong",
        "new_password": "Another#Pass42",
    },
    ("post", "/v1/auth/logout"): lambda t: {"refresh": "not-a-token"},
    ("get", "/v1/users"): lambda t: {},
    ("post", "/v1/users"): lambda t: {
        "email": "someone.new@acme.test",
        "name": "Someone",
        "role": "agent",
        "password": PASSWORD,
    },
    ("get", "/v1/users/{id}"): lambda t: {},
    ("patch", "/v1/users/{id}"): lambda t: {"name": "Renamed"},
    ("delete", "/v1/users/{id}"): lambda t: {},
    ("post", "/v1/users/{id}/reset-password"): lambda t: {"password": "Temporary#Pass42"},
    ("post", "/v1/users/{id}/reactivate"): lambda t: {},
    # API keys (B11)
    ("get", "/v1/api-keys"): lambda t: {},
    ("post", "/v1/api-keys"): lambda t: {"type": "secret", "name": "Server"},
    ("patch", "/v1/api-keys/{id}"): lambda t: {"name": "Renamed"},
    ("post", "/v1/api-keys/{id}/rotate"): lambda t: {},
    ("post", "/v1/api-keys/{id}/revoke"): lambda t: {},
    # Tenant settings (B12)
    ("get", "/v1/tenant/settings"): lambda t: {},
    ("patch", "/v1/tenant/settings"): lambda t: {"expected_version": 1, "chatbot_name": "Bot"},
    ("post", "/v1/tenant/logo-upload-url"): lambda t: {
        "content_type": "image/png",
        "size_bytes": 1000,
    },
    ("get", "/v1/tenant/settings/versions"): lambda t: {},
    ("get", "/v1/tenant/settings/versions/{version}"): lambda t: {},
    ("post", "/v1/tenant/settings/versions/{version}/rollback"): lambda t: {},
    # Knowledge sources (B13)
    ("get", "/v1/knowledge-sources"): lambda t: {},
    ("post", "/v1/knowledge-sources"): lambda t: {
        "type": "url",
        "name": "Help centre",
        "url": "https://example.com/help",
    },
    ("post", "/v1/knowledge-sources/upload-url"): lambda t: {
        "file_name": "guide.pdf",
        "content_type": "application/pdf",
        "size_bytes": 1000,
    },
    ("get", "/v1/knowledge-sources/{id}"): lambda t: {},
    ("patch", "/v1/knowledge-sources/{id}"): lambda t: {"name": "Renamed"},
    ("post", "/v1/knowledge-sources/{id}/new-version"): lambda t: {},
    ("get", "/v1/knowledge-sources/{id}/preview"): lambda t: {},
    ("get", "/v1/knowledge-sources/{id}/versions"): lambda t: {},
    ("post", "/v1/knowledge-sources/{id}/requests"): lambda t: {
        "kind": "delete",
        "reason": "Outdated",
    },
    ("post", "/v1/knowledge-sources/{id}/requests/{request_id}/approve"): lambda t: {},
    ("post", "/v1/knowledge-sources/{id}/requests/{request_id}/reject"): lambda t: {
        "reason": "Still needed"
    },
    ("post", "/v1/knowledge-sources/{id}/approve"): lambda t: {},
    ("get", "/v1/notifications"): lambda t: {},
    ("post", "/v1/notifications/read"): lambda t: {},
    ("post", "/v1/knowledge-sources/{id}/reject"): lambda t: {"reason": "Outdated"},
    # Tickets (B22)
    ("get", "/v1/tickets"): lambda t: {},
    ("get", "/v1/tickets/{id}"): lambda t: {},
    ("get", "/v1/tickets/{id}/events"): lambda t: {},
    ("post", "/v1/tickets/{id}/assign"): lambda t: {"assignee_id": str(t.agent.id)},
    ("post", "/v1/tickets/{id}/replies"): lambda t: {"message": "Hi", "used_suggestion": False},
    ("post", "/v1/tickets/{id}/resolve"): lambda t: {},
    ("post", "/v1/tickets/{id}/reopen"): lambda t: {},
    # Query types and live handoff (decision 0035)
    ("post", "/v1/tickets/{id}/query-type"): lambda t: {"query_type_id": str(general_type(t).id)},
    ("put", "/v1/auth/me/availability"): lambda t: {"available": True},
    ("post", "/v1/auth/me/heartbeat"): lambda t: {},
    ("get", "/v1/query-types"): lambda t: {},
    ("get", "/v1/query-types/specialist-choices"): lambda t: {},
    ("post", "/v1/query-types"): lambda t: {"name": "Pricing", "description": "Plans and prices"},
    ("patch", "/v1/query-types/{id}"): lambda t: {"description": "Changed"},
    ("delete", "/v1/query-types/{id}"): lambda t: {},
    # Knowledge candidates (B25)
    ("get", "/v1/knowledge-candidates"): lambda t: {},
    ("post", "/v1/knowledge-candidates"): lambda t: {
        "question": f"Question {timezone.now().timestamp()}?",
        "answer": "An answer.",
    },
    ("get", "/v1/knowledge-candidates/{id}"): lambda t: {},
    ("patch", "/v1/knowledge-candidates/{id}"): lambda t: {"answer": "Edited answer"},
    ("post", "/v1/knowledge-candidates/{id}/approve"): lambda t: {},
    ("post", "/v1/knowledge-candidates/{id}/reject"): lambda t: {"note": "Not useful"},
    # Roles decided by the owner (decision 0033)
    ("get", "/v1/permissions"): lambda t: {},
    ("get", "/v1/roles"): lambda t: {},
    ("post", "/v1/roles"): lambda t: {
        "name": f"Role {timezone.now().timestamp()}",
        "permissions": ["knowledge.view"],
    },
    ("patch", "/v1/roles/{key}"): lambda t: {
        "permissions": ["knowledge.view", "knowledge.edit", "learned_answers.review"]
    },
    ("delete", "/v1/roles/{key}"): lambda t: {},
    # Audit log (B29)
    ("get", "/v1/audit-logs"): lambda t: {},
    # Usage analytics (B31)
    ("get", "/v1/analytics/summary"): lambda t: {},
    ("get", "/v1/analytics/daily"): lambda t: {},
    ("get", "/v1/analytics/unanswered-questions"): lambda t: {},
    ("get", "/v1/usage"): lambda t: {},
}


@pytest.fixture(scope="module")
def contract_roles() -> dict:
    spec = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return {
        (method, url): operation["x-roles"]
        for url, item in spec["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and "x-roles" in operation
    }


def fill(url, tenant) -> str:
    """The URL with real ids of this tenant: {version} 1 (every company has settings version
    1), {id} as target_id, {request_id} a waiting delete request of that source."""
    url = url.replace("{version}", "1").replace("{key}", "knowledge_editor")
    if "{request_id}" in url:
        source = make_source(tenant, status="ready")
        url = url.replace("{id}", str(source.id))
        return url.replace("{request_id}", str(make_request(tenant, source).id))
    return url.replace("{id}", str(target_id(url, tenant)))


def make_request(tenant, source):
    with tenant_transaction(tenant.tenant.id):
        return KnowledgeSourceRequest.objects.create(
            tenant=tenant.tenant,
            source=source,
            kind="delete",
            reason="Outdated",
            requested_at=timezone.now(),
        )


def call(client, method, url, tenant, body):
    return getattr(client, method)(fill(url, tenant), body or None, format="json")


def test_every_endpoint_here_is_in_the_role_matrix(contract_roles):
    assert set(ENDPOINTS) <= set(contract_roles)


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS), ids=lambda e: f"{e[0]} {e[1]}")
@pytest.mark.parametrize("role", ROLES)
def test_each_role_gets_exactly_the_access_the_contract_gives(
    login_as, tenant_a, contract_roles, endpoint, role
):
    method, url = endpoint
    response = call(
        login_as(tenant_a.users[role]), method, url, tenant_a, ENDPOINTS[endpoint](tenant_a)
    )

    if role in contract_roles[endpoint]:
        assert response.status_code not in (401, 403), response.content
    else:
        assert response.status_code == 403, response.content
        assert response.json()["error"]["code"] == "permission_denied"


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS), ids=lambda e: f"{e[0]} {e[1]}")
def test_without_a_token_every_endpoint_is_401(api, tenant_a, endpoint):
    method, url = endpoint
    response = call(api, method, url, tenant_a, ENDPOINTS[endpoint](tenant_a))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
