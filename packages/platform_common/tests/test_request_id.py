"""Tests for platform_common.request_id."""
import asyncio

import pytest

from platform_common.request_id import (
    get_current_request_id,
    is_valid_request_id,
    new_request_id,
    request_id_from_header,
    reset_current_request_id,
    set_current_request_id,
)


@pytest.fixture(autouse=True)
def clean_request_id():
    reset_current_request_id()
    yield
    reset_current_request_id()


def test_no_request_id_by_default():
    assert get_current_request_id() is None


def test_set_and_get_request_id():
    set_current_request_id("abc-123")
    assert get_current_request_id() == "abc-123"


def test_reset_with_token_restores_previous_value():
    token_1 = set_current_request_id("first")
    token_2 = set_current_request_id("second")
    reset_current_request_id(token_2)
    assert get_current_request_id() == "first"
    reset_current_request_id(token_1)
    assert get_current_request_id() is None


def test_reset_without_token_clears():
    set_current_request_id("abc")
    reset_current_request_id()
    assert get_current_request_id() is None


def test_new_request_ids_are_valid_and_unique():
    ids = {new_request_id() for _ in range(100)}
    assert len(ids) == 100
    assert all(is_valid_request_id(value) for value in ids)


@pytest.mark.parametrize(
    "good_value",
    ["abc", "3f2a9c0e-1b2c-4d5e-8f90-123456789abc", "req_1.2:3", "a" * 128],
)
def test_safe_header_value_is_kept(good_value):
    assert request_id_from_header(good_value) == good_value


@pytest.mark.parametrize(
    "bad_value",
    [
        None,                      # header missing
        "",                        # empty
        "a" * 129,                 # too long
        "has space",               # space
        "line1\nfake log line",    # line break (log injection)
        "<script>",                # odd characters
        "abc\r\n",                 # carriage return
    ],
)
def test_unsafe_header_value_is_replaced(bad_value):
    result = request_id_from_header(bad_value)
    assert result != bad_value
    assert is_valid_request_id(result)


@pytest.mark.parametrize("bad_value", ["", "has space", "a\nb", "x" * 200])
def test_set_rejects_invalid_request_id(bad_value):
    with pytest.raises(ValueError):
        set_current_request_id(bad_value)
    assert get_current_request_id() is None


def test_concurrent_async_requests_do_not_share_request_id():
    async def handle_request(request_id, seen):
        set_current_request_id(request_id)
        await asyncio.sleep(0.01)
        seen.append((request_id, get_current_request_id()))

    async def run_both():
        seen = []
        await asyncio.gather(handle_request("req-a", seen), handle_request("req-b", seen))
        return seen

    for expected, actual in asyncio.run(run_both()):
        assert actual == expected
    assert get_current_request_id() is None