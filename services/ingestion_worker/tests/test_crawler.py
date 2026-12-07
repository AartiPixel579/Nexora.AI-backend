"""The real crawler (Scrapy in its own process) against a small local website."""

from __future__ import annotations

import pytest
from django.test import override_settings

from ingestion.crawl import crawl_site
from ingestion.pages import CrawlError
from tests.test_site import JS_PAGE, LocalSite, page

HTML = "text/html; charset=utf-8"
FAST = {"CRAWL_REQUEST_DELAY_SECONDS": 0, "CRAWL_JS_ENABLED": False}


def chromium_installed() -> bool:
    """True if headless Chromium can start (it is installed in the worker image)."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            playwright.chromium.launch(headless=True).close()
        return True
    except Exception:
        return False


def crawl(site: LocalSite, path="/", **limits) -> list:
    crawl_limits = {"max_pages": 200, "max_depth": 10, **limits}
    return list(crawl_site(site.url(path), crawl_limits, test_hosts=[site.host]))


def paths(pages) -> list[str]:
    return sorted(p.final_url.split("/", 3)[3] if p.final_url.count("/") > 2 else "" for p in pages)


@pytest.fixture
def site_pages():
    return {
        "/robots.txt": (200, "text/plain", "User-agent: *\nDisallow: /private\n"),
        "/": (
            200,
            HTML,
            page("Home", ["/a", "/b", "/private/x", "https://other.example/", "/logo.png"]),
        ),
        "/a": (200, HTML, page("A", ["/a/deeper", "/"])),
        "/b": (200, HTML, page("B")),
        "/a/deeper": (200, HTML, page("Deeper")),
        "/private/x": (200, HTML, page("Private")),
        "/logo.png": (200, "image/png", b"\x89PNG"),
    }


@override_settings(**FAST)
def test_crawls_the_same_website_and_respects_robots_txt(site_pages):
    with LocalSite(site_pages) as site:
        pages = crawl(site)

    assert paths(pages) == ["", "a", "a/deeper", "b"]
    assert "/private/x" not in site.requests  # robots.txt
    assert all(p.content_type == "text/html" and p.status_code == 200 for p in pages)
    home = next(p for p in pages if p.final_url.endswith(f"{site.host}/"))
    assert b"<h1>Home</h1>" in home.body


@override_settings(**FAST)
def test_max_pages(site_pages):
    with LocalSite(site_pages) as site:
        pages = crawl(site, max_pages=2)

    assert len(pages) == 2


@override_settings(**FAST)
def test_max_depth(site_pages):
    with LocalSite(site_pages) as site:
        pages = crawl(site, max_depth=1)

    assert paths(pages) == ["", "a", "b"]  # /a/deeper is 2 clicks away
    assert "/a/deeper" not in site.requests


@override_settings(**FAST)
def test_depth_0_reads_only_the_start_page(site_pages):
    with LocalSite(site_pages) as site:
        assert paths(crawl(site, max_depth=0)) == [""]


@override_settings(**FAST)
def test_start_page_error_fails_the_crawl():
    with LocalSite({}) as site:
        with pytest.raises(CrawlError, match="HTTP 404"):
            crawl(site, "/missing")


@override_settings(**FAST)
def test_start_page_forbidden_by_robots_txt(site_pages):
    with LocalSite(site_pages) as site:
        with pytest.raises(CrawlError, match="robots.txt"):
            crawl(site, "/private/x")


@override_settings(**FAST)
def test_start_page_that_is_not_html():
    with LocalSite({"/file.pdf": (200, "application/pdf", b"%PDF-1.7")}) as site:
        with pytest.raises(CrawlError, match="not a web page"):
            crawl(site, "/file.pdf")


@override_settings(**FAST)
def test_redirect_to_an_internal_address_is_blocked():
    pages = {
        "/": (200, HTML, page("Home", ["/go"])),
        "/go": (302, HTML, "http://169.254.169.254/latest/meta-data/"),
    }
    with LocalSite(pages) as site:
        result = crawl(site)

    assert paths(result) == [""]


@override_settings(**FAST)
def test_start_url_redirecting_to_an_internal_address_fails():
    with LocalSite({"/": (302, HTML, "http://10.0.0.5/admin")}) as site:
        with pytest.raises(CrawlError, match="not a public website"):
            crawl(site)


@override_settings(**FAST, CRAWL_MAX_PAGE_BYTES=1000)
def test_page_larger_than_the_limit():
    with LocalSite({"/": (200, HTML, page("Big", text="x" * 5000))}) as site:
        with pytest.raises(CrawlError, match="larger than the allowed size"):
            crawl(site)


@override_settings(**FAST, CRAWL_PAGE_TIMEOUT_SECONDS=1)
def test_slow_website():
    with LocalSite({"/": ("slow", HTML, page("Slow"))}) as site:
        with pytest.raises(CrawlError, match="took too long"):
            crawl(site)


@override_settings(**FAST)
def test_website_that_does_not_answer():
    with LocalSite({}) as site:
        host = site.host
    # the site is stopped now: nothing listens on that port any more
    with pytest.raises(CrawlError, match="could not be reached"):
        list(crawl_site(f"http://{host}/", None, test_hosts=[host]))


def test_unsafe_start_url_never_starts_a_crawl():
    with pytest.raises(CrawlError, match="not a public website"):
        list(crawl_site("http://169.254.169.254/", None))


@override_settings(**FAST)
def test_javascript_page_is_kept_as_is_when_the_browser_is_off():
    with LocalSite({"/": (200, HTML, JS_PAGE)}) as site:
        pages = crawl(site)

    assert len(pages) == 1
    assert pages[0].rendered is False
    assert b"Built by JavaScript" not in pages[0].body


@pytest.mark.skipif(not chromium_installed(), reason="Chromium is not installed")
@override_settings(CRAWL_REQUEST_DELAY_SECONDS=0, CRAWL_JS_ENABLED=True)
def test_javascript_page_is_read_with_the_browser(site_pages):
    site_pages["/"] = (200, HTML, JS_PAGE.replace("</body>", '<a href="/b">b</a></body>'))
    with LocalSite(site_pages) as site:
        pages = crawl(site)

    home = next(p for p in pages if p.final_url.endswith(f"{site.host}/"))
    assert home.rendered is True
    assert b"Built by JavaScript" in home.body
    normal = next(p for p in pages if p.final_url.endswith("/b"))
    assert normal.rendered is False  # pages with enough text skip the browser
