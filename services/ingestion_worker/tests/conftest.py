"""Shared test helpers for the ingestion worker.

- FakeCore: stands in for core-service's internal endpoints (B13 is not built yet).
  It checks every call carries a valid service token for the right tenant.
- storage: the REAL file storage from docker-compose (SeaweedFS), under a random
  tenant ID that is deleted again after the test.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import httpx
import pytest

from ingestion.core_client import CoreClient
from ingestion.storage import RawStorage
from platform_common.request_id import reset_current_request_id
from platform_common.tenancy.context import reset_current_tenant, tenant_context
from platform_common.tenancy.service_token import SERVICE_TOKEN_HEADER, verify_service_token

SOURCE_PREFIX = "/internal/v1/knowledge-sources/"


def make_source(source_id: uuid.UUID, **changes) -> dict:
    """An InternalKnowledgeSource as core-service returns it (docs/openapi/core.yaml)."""
    source = {
        "id": str(source_id),
        "type": "url",
        "name": "Help centre",
        "url": "https://example.com/help",
        "status": "approved",
        "status_detail": None,
        "version": 1,
        "active_version": None,
        "crawl": {"max_pages": 200, "max_depth": 10},
    }
    source.update(changes)
    return source


class FakeCore:
    """In-memory core-service: GET/DELETE a source, PATCH its status, POST purged (0034)."""

    def __init__(self, tenant_id: uuid.UUID):
        self.tenant_id = tenant_id
        self.sources: dict[str, dict] = {}
        self.calls: list[tuple[str, str, dict | None]] = []
        self.status_updates: list[dict] = []
        self.fail_with: int | None = None  # e.g. 503: answer every call with this status

    def add(self, source: dict) -> dict:
        self.sources[source["id"]] = source
        return source

    def client(self) -> CoreClient:
        return CoreClient(base_url="http://core.test", transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        identity = verify_service_token(
            request.headers.get(SERVICE_TOKEN_HEADER), audience="core-service"
        )
        assert identity.tenant_id == self.tenant_id, "service token has the wrong tenant"

        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if self.fail_with:
            return httpx.Response(self.fail_with, json={"error": {"code": "internal_error"}})

        assert request.url.path.startswith(SOURCE_PREFIX)
        source_id, _, action = request.url.path[len(SOURCE_PREFIX) :].partition("/")
        source = self.sources.get(source_id)
        if source is None:
            return httpx.Response(404, json={"error": {"code": "not_found"}})

        if request.method == "GET" and not action:
            return httpx.Response(200, json=source)
        if request.method == "PATCH" and action == "status":
            if body["version"] != source["version"]:
                return httpx.Response(409, json={"error": {"code": "conflict"}})
            self.status_updates.append(body)
            source["status"] = body["status"]
            source["status_detail"] = body.get("status_detail")
            return httpx.Response(200, json=source)
        if request.method == "DELETE" and not action:
            if source["status"] != "deleting":
                return httpx.Response(409, json={"error": {"code": "conflict"}})
            source["status"] = "deleted"  # kept, restorable (decision 0034)
            return httpx.Response(204)
        if request.method == "POST" and action == "purged":
            removed_after = source.get("removed_after")
            due = removed_after and datetime.fromisoformat(removed_after) <= datetime.now(UTC)
            if source["status"] != "deleted" or not due:
                return httpx.Response(409, json={"error": {"code": "conflict"}})
            del self.sources[source_id]
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture(autouse=True)
def clean_context():
    reset_current_tenant()
    reset_current_request_id()
    yield
    reset_current_tenant()
    reset_current_request_id()


@pytest.fixture
def tenant_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def in_tenant(tenant_id):
    """Run the test inside tenant_context, like a task does."""
    with tenant_context(tenant_id):
        yield tenant_id


@pytest.fixture
def fake_core(tenant_id) -> FakeCore:
    return FakeCore(tenant_id)


@pytest.fixture
def storage(tenant_id):
    """The real storage (SeaweedFS); everything of the test tenant is removed afterwards."""
    raw = RawStorage()
    yield raw
    raw.delete_tenant(tenant_id)
