"""Calls to core-service's internal endpoints (fake core, B13 is not built yet)."""

import uuid

import httpx
import pytest

from ingestion.core_client import CoreClient, CoreClientError, CoreUnavailable
from platform_common.request_id import set_current_request_id
from platform_common.tenancy.context import TenantNotSetError
from tests.conftest import make_source


def test_get_source(in_tenant, fake_core):
    source = fake_core.add(make_source(uuid.uuid4()))

    assert fake_core.client().get_source(uuid.UUID(source["id"])) == source
    assert fake_core.calls[0][:2] == ("GET", f"/internal/v1/knowledge-sources/{source['id']}")


def test_missing_source_is_none(in_tenant, fake_core):
    assert fake_core.client().get_source(uuid.uuid4()) is None


def test_update_status_sends_the_contract_body(in_tenant, fake_core):
    source = fake_core.add(make_source(uuid.uuid4(), version=3))

    ok = fake_core.client().update_status(
        uuid.UUID(source["id"]), 3, "failed", status_detail="The website could not be reached."
    )

    assert ok is True
    assert fake_core.status_updates == [
        {"version": 3, "status": "failed", "status_detail": "The website could not be reached."}
    ]


def test_update_for_an_old_version_is_ignored(in_tenant, fake_core):
    source = fake_core.add(make_source(uuid.uuid4(), version=3))

    assert fake_core.client().update_status(uuid.UUID(source["id"]), 2, "ingesting") is False


def test_delete_source(in_tenant, fake_core):
    source = fake_core.add(make_source(uuid.uuid4(), status="deleting"))

    assert fake_core.client().delete_source(uuid.UUID(source["id"])) is True
    assert source["status"] == "deleted"  # kept for a restore (decision 0034)


def test_purged_asks_core_to_remove_the_row(in_tenant, fake_core):
    source = fake_core.add(
        make_source(uuid.uuid4(), status="deleted", removed_after="2026-01-01T00:00:00+00:00")
    )

    assert fake_core.client().purged(uuid.UUID(source["id"])) is True
    assert fake_core.calls[-1][:2] == (
        "POST",
        f"/internal/v1/knowledge-sources/{source['id']}/purged",
    )
    assert fake_core.sources == {}
    assert fake_core.client().purged(uuid.UUID(source["id"])) is True  # gone = done


def test_purged_refused_when_core_says_no(in_tenant, fake_core):
    source = fake_core.add(make_source(uuid.uuid4(), status="ready"))

    assert fake_core.client().purged(uuid.UUID(source["id"])) is False


def test_delete_of_a_missing_source_counts_as_done(in_tenant, fake_core):
    assert fake_core.client().delete_source(uuid.uuid4()) is True


def test_delete_refused_when_not_deleting(in_tenant, fake_core):
    source = fake_core.add(make_source(uuid.uuid4(), status="ready"))

    assert fake_core.client().delete_source(uuid.UUID(source["id"])) is False


def test_server_error_means_try_again_later(in_tenant, fake_core):
    fake_core.fail_with = 503

    with pytest.raises(CoreUnavailable):
        fake_core.client().get_source(uuid.uuid4())


def test_connection_error_means_try_again_later(in_tenant):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    client = CoreClient(base_url="http://core.test", transport=httpx.MockTransport(refuse))

    with pytest.raises(CoreUnavailable):
        client.get_source(uuid.uuid4())


def test_other_client_errors_are_not_retried(in_tenant):
    client = CoreClient(
        base_url="http://core.test",
        transport=httpx.MockTransport(lambda request: httpx.Response(400, json={})),
    )

    with pytest.raises(CoreClientError):
        client.get_source(uuid.uuid4())


def test_request_id_is_passed_on(in_tenant, fake_core):
    seen = {}

    def handler(request):
        seen["id"] = request.headers.get("x-request-id")
        return httpx.Response(404)

    set_current_request_id("job-123")
    CoreClient(base_url="http://core.test", transport=httpx.MockTransport(handler)).get_source(
        uuid.uuid4()
    )

    assert seen["id"] == "job-123"


def test_calls_need_a_tenant(fake_core):
    with pytest.raises(TenantNotSetError):
        fake_core.client().get_source(uuid.uuid4())
