"""Tests for platform_common.tenancy.context."""

import asyncio
import threading
import uuid

import pytest

from platform_common.tenancy.context import (
    TenantNotSetError,
    get_current_tenant,
    require_current_tenant,
    reset_current_tenant,
    set_current_tenant,
    tenant_context,
)

TENANT_A = uuid.UUID("11111111-1111-1111-1111-111111111111")
TENANT_B = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.fixture(autouse=True)
def clean_tenant():
    """Every test starts and ends with no tenant set."""
    reset_current_tenant()
    yield
    reset_current_tenant()


def test_no_tenant_by_default():
    assert get_current_tenant() is None


def test_set_and_get_tenant():
    set_current_tenant(TENANT_A)
    assert get_current_tenant() == TENANT_A


def test_uuid_string_is_converted_to_uuid():
    set_current_tenant(str(TENANT_A))
    assert get_current_tenant() == TENANT_A
    assert isinstance(get_current_tenant(), uuid.UUID)


@pytest.mark.parametrize("bad_value", ["not-a-uuid", "", "123", "tenant-1"])
def test_invalid_string_is_rejected(bad_value):
    with pytest.raises(ValueError):
        set_current_tenant(bad_value)
    assert get_current_tenant() is None


@pytest.mark.parametrize("bad_value", [123, None, 1.5, b"bytes"])
def test_wrong_type_is_rejected(bad_value):
    with pytest.raises(TypeError):
        set_current_tenant(bad_value)
    assert get_current_tenant() is None


def test_reset_with_token_restores_previous_value():
    token_a = set_current_tenant(TENANT_A)
    token_b = set_current_tenant(TENANT_B)
    assert get_current_tenant() == TENANT_B
    reset_current_tenant(token_b)
    assert get_current_tenant() == TENANT_A
    reset_current_tenant(token_a)
    assert get_current_tenant() is None


def test_reset_without_token_clears_tenant():
    set_current_tenant(TENANT_A)
    reset_current_tenant()
    assert get_current_tenant() is None


def test_require_current_tenant_returns_tenant():
    set_current_tenant(TENANT_A)
    assert require_current_tenant() == TENANT_A


def test_require_current_tenant_raises_when_missing():
    with pytest.raises(TenantNotSetError):
        require_current_tenant()


def test_tenant_context_sets_and_restores():
    with tenant_context(TENANT_A) as tenant_id:
        assert tenant_id == TENANT_A
        assert get_current_tenant() == TENANT_A
    assert get_current_tenant() is None


def test_tenant_context_restores_after_error():
    with pytest.raises(RuntimeError):
        with tenant_context(TENANT_A):
            raise RuntimeError("something failed")
    assert get_current_tenant() is None


def test_nested_tenant_context():
    with tenant_context(TENANT_A):
        with tenant_context(TENANT_B):
            assert get_current_tenant() == TENANT_B
        assert get_current_tenant() == TENANT_A
    assert get_current_tenant() is None


def test_concurrent_async_requests_do_not_share_tenant():
    """Two 'requests' running at the same time (like under Uvicorn) keep their own tenant."""

    async def handle_request(tenant_id, seen):
        set_current_tenant(tenant_id)
        await asyncio.sleep(0.01)  # let the other request run in between
        seen.append((tenant_id, get_current_tenant()))

    async def run_both():
        seen = []
        await asyncio.gather(handle_request(TENANT_A, seen), handle_request(TENANT_B, seen))
        return seen

    seen = asyncio.run(run_both())
    assert len(seen) == 2
    for expected, actual in seen:
        assert actual == expected
    assert get_current_tenant() is None  # the outer code was not affected


def test_threads_do_not_share_tenant():
    """Two threads (like a sync server) keep their own tenant."""
    both_set = threading.Barrier(2)
    seen = {}

    def handle_request(name, tenant_id):
        set_current_tenant(tenant_id)
        both_set.wait()  # make sure both threads have set their tenant
        seen[name] = get_current_tenant()

    threads = [
        threading.Thread(target=handle_request, args=("a", TENANT_A)),
        threading.Thread(target=handle_request, args=("b", TENANT_B)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert seen == {"a": TENANT_A, "b": TENANT_B}
    assert get_current_tenant() is None
