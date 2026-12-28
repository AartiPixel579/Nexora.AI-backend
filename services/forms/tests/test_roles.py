"""Each endpoint gives exactly the access of the contract's role matrix (x-roles in
docs/openapi/forms.yaml), with core's access tokens checked here (decision 0023).

  allowed role     -> anything but 401/403
  not allowed role -> 403 permission_denied
  no token         -> 401 not_authenticated
"""

import os
from pathlib import Path

import pytest
import yaml

from platform_common.user_token import ALL_ROLES
from tests.conftest import TENANT_A, client_for, template_body

pytestmark = pytest.mark.django_db
CONTRACT = Path(os.environ.get("CONTRACTS_DIR", "/contracts")) / "forms.yaml"

ENDPOINTS = {
    ("post", "/v1/forms/templates/upload-url"): {
        "file_name": "a.pdf", "content_type": "application/pdf", "size_bytes": 10,
    },  # fmt: skip
    ("get", "/v1/forms/templates"): None,
    ("post", "/v1/forms/templates"): template_body(),
    ("get", "/v1/forms/templates/{id}"): None,
    ("patch", "/v1/forms/templates/{id}"): {"name": "Renamed"},
    ("delete", "/v1/forms/templates/{id}"): None,
    ("get", "/v1/forms/templates/{id}/document"): None,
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


def call(client, method, url, body):
    if "{id}" in url:
        admin = client_for(TENANT_A, "admin")
        template = admin.post("/v1/forms/templates", template_body(), format="json").json()
        url = url.replace("{id}", template["id"])
    return getattr(client, method)(url, body, format="json")


def test_every_template_endpoint_is_in_the_role_matrix(contract_roles):
    assert set(ENDPOINTS) <= set(contract_roles)


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS), ids=lambda e: f"{e[0]} {e[1]}")
# The fixed roles; forms are not part of the product now (decision 0011 dashboard), so roles
# the owner created (decision 0033, "custom") are not given forms rights here
@pytest.mark.parametrize("role", [role for role in ALL_ROLES if role != "custom"])
def test_each_role_gets_exactly_the_access_the_contract_gives(contract_roles, endpoint, role):
    method, url = endpoint
    response = call(client_for(TENANT_A, role), method, url, ENDPOINTS[endpoint])

    if role in contract_roles[endpoint]:
        assert response.status_code not in (401, 403), response.content
    else:
        assert response.status_code == 403, response.content
        assert response.json()["error"]["code"] == "permission_denied"


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS), ids=lambda e: f"{e[0]} {e[1]}")
def test_without_a_valid_token_every_endpoint_is_401(api, endpoint):
    method, url = endpoint
    for client in (api, _with_header(api, "Bearer not-a-token")):
        response = call(client, method, url, ENDPOINTS[endpoint])
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "not_authenticated"


def _with_header(client, header):
    client.credentials(HTTP_AUTHORIZATION=header)
    return client
