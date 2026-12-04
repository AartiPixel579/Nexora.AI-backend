"""The code must match the API contract (B06).

The contract (docs/openapi/<schema>.yaml) is the source of truth. docker-compose.yml
mounts docs/openapi read-only at /contracts, locally and in CI.

These tests check that:
- every endpoint the code exposes (path + method) is in this service's contract,
- the error codes of platform-common and of the contract are the same.
Endpoints in the contract that are not built yet are fine: they arrive task by task.
"""

import os
from pathlib import Path

import pytest
import yaml
from django.conf import settings
from drf_spectacular.generators import SchemaGenerator

from platform_common.errors import ERROR_CODES

CONTRACTS_DIR = Path(os.environ.get("CONTRACTS_DIR", "/contracts"))
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def operations(spec: dict) -> set[tuple[str, str]]:
    """All (path, method) pairs of an OpenAPI document."""
    return {
        (url, method)
        for url, item in (spec.get("paths") or {}).items()
        for method in item
        if method in HTTP_METHODS
    }


@pytest.fixture(scope="module")
def contract() -> dict:
    # The file name is the service's schema name: core.yaml, chat.yaml, voice.yaml, forms.yaml
    path = CONTRACTS_DIR / f"{settings.DB_SCHEMA}.yaml"
    assert path.is_file(), f"{path} not found - is docs/openapi mounted at /contracts?"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_contract_belongs_to_this_service(contract):
    assert contract["info"]["title"] == f"Nexora.AI {settings.SERVICE_NAME} API"


def test_every_endpoint_in_the_code_is_in_the_contract(contract):
    generated = SchemaGenerator().get_schema(request=None, public=True)

    not_in_contract = sorted(operations(generated) - operations(contract))

    assert not not_in_contract, (
        f"Endpoints in the code but not in the contract: {not_in_contract}. "
        "Change the contract first (reviewed PR), or fix the path / method."
    )


def test_health_is_in_the_contract(contract):
    assert ("/health/", "get") in operations(contract)


def test_error_codes_match_the_contract(contract):
    contract_codes = contract["components"]["schemas"]["ErrorBody"]["properties"]["code"]["enum"]

    assert set(contract_codes) == ERROR_CODES
