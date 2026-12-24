"""Calls to core-service's internal endpoints (B14 - Kiran).

Contract: docs/openapi/core.yaml, paths /internal/v1/knowledge-sources/...
Every call carries a fresh service token for the current tenant
(platform_common.headers.internal_headers), so it must run inside tenant_context().
"""

from __future__ import annotations

import uuid

import httpx
from django.conf import settings

from platform_common.headers import internal_headers
from platform_common.tenancy.context import require_current_tenant

SOURCES_PATH = "/internal/v1/knowledge-sources"


class CoreUnavailable(Exception):
    """core-service could not be reached or had a server error: try again later."""


class CoreClientError(Exception):
    """core-service rejected the call (a bug on one side): do not retry."""


class CoreClient:
    def __init__(self, base_url: str | None = None, transport: httpx.BaseTransport | None = None):
        self.base_url = (base_url or settings.CORE_SERVICE_URL).rstrip("/")
        self.transport = transport

    def get_source(self, source_id: uuid.UUID) -> dict | None:
        """The source with ingestion details, or None if it no longer exists."""
        response = self._request("GET", f"{SOURCES_PATH}/{source_id}")
        if response.status_code == 404:
            return None
        self._raise_for_status(response)
        return response.json()

    def update_status(
        self,
        source_id: uuid.UUID,
        version: int,
        status: str,
        *,
        status_detail: str | None = None,
        chunk_count: int | None = None,
        pages_total: int | None = None,
        pages_ready: int | None = None,
        pages_failed: int | None = None,
    ) -> bool:
        """Report progress. False = core ignored it (409: an older version, or gone).
        Page counters only for sources with pages (PDF, websites), never for DOCX (0015)."""
        body = {"version": version, "status": status}
        if status_detail is not None:
            body["status_detail"] = status_detail
        for name, value in (
            ("chunk_count", chunk_count),
            ("pages_total", pages_total),
            ("pages_ready", pages_ready),
            ("pages_failed", pages_failed),
        ):
            if value is not None:
                body[name] = value
        response = self._request("PATCH", f"{SOURCES_PATH}/{source_id}/status", json=body)
        if response.status_code in (404, 409):
            return False
        self._raise_for_status(response)
        return True

    def delete_source(self, source_id: uuid.UUID) -> bool:
        """The chunks are gone: core marks the source deleted (restorable, decision 0034).
        False = core refused (409: not in status deleting)."""
        response = self._request("DELETE", f"{SOURCES_PATH}/{source_id}")
        if response.status_code == 404:
            return True  # already gone: that is what we wanted
        if response.status_code == 409:
            return False
        self._raise_for_status(response)
        return True

    def purged(self, source_id: uuid.UUID) -> bool:
        """Every file is gone: ask core to remove the row for good (decision 0034).
        False = core refused (409: not deleted, or its restore time is not over)."""
        response = self._request("POST", f"{SOURCES_PATH}/{source_id}/purged")
        if response.status_code == 404:
            return True  # already gone: that is what we wanted
        if response.status_code == 409:
            return False
        self._raise_for_status(response)
        return True

    # -----------------------------------------------------------------
    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        headers = internal_headers(settings.CORE_SERVICE_NAME, tenant_id=require_current_tenant())
        try:
            with httpx.Client(
                base_url=self.base_url,
                transport=self.transport,
                timeout=settings.CORE_TIMEOUT_SECONDS,
            ) as client:
                return client.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise CoreUnavailable(f"{method} {path}: {exc.__class__.__name__}") from exc

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.status_code >= 500:
            raise CoreUnavailable(f"core-service answered {response.status_code}")
        if response.status_code >= 400:
            raise CoreClientError(
                f"core-service answered {response.status_code}: {response.text[:300]}"
            )
