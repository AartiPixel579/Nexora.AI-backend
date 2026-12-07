"""Fetching the start page: safe redirects, limits and plain error messages."""

import httpx
import pytest
from django.test import override_settings

from ingestion.fetcher import CrawlError, fetch_start_page

PUBLIC = "93.184.215.14"


def public_dns(host):
    return ["10.0.0.9"] if host == "internal.example.com" else [PUBLIC]


def fetch(url, handler):
    return fetch_start_page(url, transport=httpx.MockTransport(handler), resolve=public_dns)


def html(text="<h1>Help</h1>", status=200, **headers):
    headers = {"content-type": "text/html; charset=utf-8", **headers}
    return httpx.Response(status, content=text.encode(), headers=headers)


def test_fetches_the_page():
    pages = fetch("https://example.com/help", lambda request: html())

    assert len(pages) == 1
    page = pages[0]
    assert page.url == page.final_url == "https://example.com/help"
    assert page.status_code == 200
    assert page.content_type == "text/html"
    assert page.body == b"<h1>Help</h1>"


def test_sends_our_user_agent():
    seen = {}

    def handler(request):
        seen["agent"] = request.headers["user-agent"]
        return html()

    fetch("https://example.com/", handler)

    assert seen["agent"].startswith("NexoraBot")


def test_follows_a_safe_redirect():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return html("new page")

    page = fetch("https://example.com/old", handler)[0]

    assert page.final_url == "https://example.com/new"
    assert page.body == b"new page"


def test_redirect_to_an_internal_address_is_blocked():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://internal.example.com/admin"})

    with pytest.raises(CrawlError, match="not a public website"):
        fetch("https://example.com/", handler)
    assert calls == ["https://example.com/"]  # the internal address was never requested


def test_unsafe_start_url_is_never_requested():
    def handler(request):
        raise AssertionError("must not be called")

    with pytest.raises(CrawlError):
        fetch("http://169.254.169.254/latest/meta-data/", handler)


def test_too_many_redirects():
    with pytest.raises(CrawlError, match="too many times"):
        fetch("https://example.com/", lambda r: httpx.Response(302, headers={"location": "/again"}))


@pytest.mark.parametrize("status", [404, 500])
def test_error_status_is_reported(status):
    with pytest.raises(CrawlError, match=f"HTTP {status}"):
        fetch("https://example.com/", lambda request: html(status=status))


@override_settings(CRAWL_MAX_PAGE_BYTES=10)
def test_page_too_large_by_content_length():
    with pytest.raises(CrawlError, match="larger than the allowed size"):
        fetch("https://example.com/", lambda request: html("x" * 11))


@override_settings(CRAWL_MAX_PAGE_BYTES=10)
def test_page_too_large_without_content_length():
    def handler(request):
        stream = httpx.ByteStream(b"x" * 11)  # no Content-Length header
        return httpx.Response(200, stream=stream, headers={"content-type": "text/html"})

    with pytest.raises(CrawlError, match="larger than the allowed size"):
        fetch("https://example.com/", handler)


def test_timeout_has_a_plain_message():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(CrawlError, match="took too long"):
        fetch("https://example.com/", handler)


def test_connection_error_has_a_plain_message():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(CrawlError, match="could not be reached"):
        fetch("https://example.com/", handler)


def test_missing_content_type():
    page = fetch("https://example.com/", lambda request: httpx.Response(200, content=b"data"))[0]

    assert page.content_type == "application/octet-stream"
