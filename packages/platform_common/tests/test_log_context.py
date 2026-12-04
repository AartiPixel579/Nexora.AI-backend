"""Tests for platform_common.log_context."""

import logging
import uuid

import pytest

from platform_common.log_context import LOG_FORMAT, RequestContextLogFilter
from platform_common.request_id import reset_current_request_id, set_current_request_id
from platform_common.tenancy.context import reset_current_tenant, tenant_context

TENANT_A = uuid.UUID("11111111-1111-1111-1111-111111111111")


@pytest.fixture(autouse=True)
def clean_context():
    reset_current_tenant()
    reset_current_request_id()
    yield
    reset_current_tenant()
    reset_current_request_id()


def make_record():
    return logging.LogRecord("test", logging.INFO, __file__, 1, "hello", None, None)


def test_dash_when_nothing_is_set():
    record = make_record()
    assert RequestContextLogFilter().filter(record) is True
    assert record.request_id == "-"
    assert record.tenant_id == "-"


def test_request_id_and_tenant_are_added():
    set_current_request_id("req-42")
    with tenant_context(TENANT_A):
        record = make_record()
        RequestContextLogFilter().filter(record)
    assert record.request_id == "req-42"
    assert record.tenant_id == str(TENANT_A)


def test_log_format_works_with_the_filter():
    set_current_request_id("req-42")
    record = make_record()
    RequestContextLogFilter().filter(record)
    line = logging.Formatter(LOG_FORMAT).format(record)
    assert "request_id=req-42" in line
    assert "tenant_id=-" in line
    assert line.endswith("hello")


def test_filter_on_a_real_logger(caplog):
    logger = logging.getLogger("platform_common_test")
    log_filter = RequestContextLogFilter()
    logger.addFilter(log_filter)
    try:
        set_current_request_id("req-99")
        with caplog.at_level(logging.INFO, logger="platform_common_test"):
            logger.info("something happened")
    finally:
        logger.removeFilter(log_filter)
    assert caplog.records[0].request_id == "req-99"
