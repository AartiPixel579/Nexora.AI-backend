"""The real crawler (Scrapy in its own process) against a small local website."""

from __future__ import annotations

import pytest
from django.test import override_settings

from ingestion.crawl import crawl_limits, crawl_site
from ingestion.crawler.spider import in_scope, path_scope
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
def test_max_depth():
    pages = {
        "/": (200, HTML, page("Home", ["/one"])),
        "/one": (200, HTML, page("One", ["/one/two"])),
        "/one/two": (200, HTML, page("Two", ["/one/two/three"])),
        "/one/two/three": (200, HTML, page("Three")),
    }
    with LocalSite(pages) as site:
        found = crawl(site, max_depth=2)

    assert paths(found) == ["", "one", "one/two"]  # /one/two/three is 3 clicks away
    assert "/one/two/three" not in site.requests


@pytest.mark.parametrize(
    ("asked", "used"),
    [
        ({"max_depth": 0}, {"max_depth": 2}),  # 0025: depth 2-10
        ({"max_depth": 1}, {"max_depth": 2}),
        ({"max_depth": 15}, {"max_depth": 10}),
        ({"max_pages": 0}, {"max_pages": 1}),  # pages 1-1000
        ({"max_pages": 5000}, {"max_pages": 1000}),
        ({"max_depth": "x"}, {"max_depth": 10}),  # nonsense: the default
        ({}, {"max_pages": 200, "max_depth": 10}),
        (None, {"max_pages": 200, "max_depth": 10}),
    ],
)
def test_limits_from_core_are_kept_in_the_platform_range(asked, used):
    limits = crawl_limits(asked)
    for name, value in used.items():
        assert limits[name] == value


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


# ------------------------------------------------- order and section (0006, amended)
@override_settings(**FAST)
def test_closest_pages_come_first():
    # Footer links come last on a page; deep pages behind them must not use up the budget
    deep = {f"/footer/{i}": (200, HTML, page(f"F{i}", [f"/footer/{i + 1}"])) for i in range(10)}
    pages = {
        "/": (200, HTML, page("Home", ["/a", "/b", "/footer/0"])),
        "/a": (200, HTML, page("A", ["/a/1"])),
        "/b": (200, HTML, page("B")),
        "/a/1": (200, HTML, page("A1")),
        **deep,
    }
    with LocalSite(pages) as site:
        found = crawl(site, max_pages=4)

    order = [p.final_url.split(site.host, 1)[1] for p in found]
    assert order == ["/", "/a", "/b", "/footer/0"]


LONG = "This help centre explains how to reset your password and manage your account. " * 4


def framed(title: str, content_links=(), menu_links=(), footer_links=(), main=True) -> str:
    """A page with a menu, a main content and a footer (like most real websites)."""

    def anchors(links):
        return "".join(f'<a href="{href}">{href}</a> ' for href in links)

    tag = "main" if main else "div"
    return (
        f"<html><head><title>{title}</title></head><body>"
        f"<nav>{anchors(menu_links)}</nav>"
        f"<{tag}><h1>{title}</h1><p>{LONG}</p>{anchors(content_links)}</{tag}>"
        f"<footer>{anchors(footer_links)}</footer></body></html>"
    )


@pytest.mark.parametrize("main", [True, False])
@override_settings(**FAST)
def test_section_pages_and_one_step_out_from_the_main_content(main):
    pages = {
        "/help/": (
            200,
            HTML,
            framed(
                "Help",
                content_links=["/help/a", "/guides/tax"],  # an article outside the section
                menu_links=["/help/menu-page", "/shop"],  # menu: only section pages count
                footer_links=["/privacy", "/careers"],
                main=main,
            ),
        ),
        "/help/a": (200, HTML, framed("A", content_links=["/help/a/b", "/blog/x"])),
        "/help/a/b": (200, HTML, framed("B")),
        "/help/menu-page": (200, HTML, framed("Menu page")),
        "/guides/tax": (200, HTML, framed("Tax", content_links=["/guides/more"])),
        "/blog/x": (200, HTML, framed("Blog")),
        "/guides/more": (200, HTML, framed("More")),
        "/shop": (200, HTML, framed("Shop")),
        "/privacy": (200, HTML, framed("Privacy")),
        "/careers": (200, HTML, framed("Careers")),
    }
    with LocalSite(pages) as site:
        found = crawl(site, "/help/")

    assert paths(found) == ["blog/x", "guides/tax", "help/", "help/a", "help/a/b", "help/menu-page"]
    # nothing followed from outside pages; menu and footer links outside the section ignored
    assert not {"/guides/more", "/shop", "/privacy", "/careers"} & set(site.requests)


@override_settings(**FAST)
def test_closer_pages_come_before_deeper_section_pages():
    pages = {
        "/help/": (200, HTML, framed("Help", content_links=["/help/a", "/guides/tax"])),
        "/help/a": (200, HTML, framed("A", content_links=["/help/a/b"])),
        "/help/a/b": (200, HTML, framed("B")),
        "/guides/tax": (200, HTML, framed("Tax")),
    }
    with LocalSite(pages) as site:
        order = [p.final_url.split(site.host, 1)[1] for p in crawl(site, "/help/", max_pages=3)]
    assert order == ["/help/", "/help/a", "/guides/tax"]


@override_settings(**FAST)
def test_a_file_as_start_page_uses_its_folder():
    pages = {
        "/docs/index.html": (
            200,
            HTML,
            framed("Docs", content_links=["/docs/install.html"], menu_links=["/shop.html"]),
        ),
        "/docs/install.html": (200, HTML, framed("Install")),
        "/shop.html": (200, HTML, framed("Shop")),
    }
    with LocalSite(pages) as site:
        assert paths(crawl(site, "/docs/index.html")) == ["docs/index.html", "docs/install.html"]


CHALLENGE = (
    "<html><head><title>Client Challenge</title></head><body><noscript>JavaScript is disabled"
    " in your browser. Please enable JavaScript to proceed.</noscript>"
    "<script src='/_fs-ch-1T1/script.js'></script></body></html>"
)
CLOUDFLARE = (
    "<html><head><title>Just a moment...</title></head><body>"
    "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate.js'></script></body></html>"
)


@override_settings(**FAST)
def test_a_bot_protection_start_page_fails_the_crawl_with_a_plain_message():
    with LocalSite({"/": (200, HTML, CHALLENGE)}) as site:
        with pytest.raises(CrawlError, match="bot protection"):
            crawl(site)


@override_settings(**FAST)
def test_bot_protection_pages_are_not_saved():
    pages = {
        "/": (200, HTML, framed("Home", content_links=["/a", "/wall"])),
        "/a": (200, HTML, framed("A")),
        "/wall": (200, HTML, CLOUDFLARE),
    }
    with LocalSite(pages) as site:
        assert paths(crawl(site)) == ["", "a"]


def test_challenge_detection_needs_a_small_page():
    from scrapy.http import HtmlResponse

    from ingestion.crawler.spider import is_challenge

    def response(body: str):
        return HtmlResponse("https://x.com/", body=body.encode(), encoding="utf-8")

    assert is_challenge(response(CHALLENGE))
    assert is_challenge(response(CLOUDFLARE))
    big = "<html><head><title>Access denied: what it means</title></head><body>" + LONG * 200
    assert not is_challenge(response(big + "</body></html>"))
    assert not is_challenge(response(framed("Help")))


@override_settings(**FAST)
def test_the_section_follows_a_redirected_start_page_but_not_other_redirects():
    pages = {
        "/start": (301, HTML, "/en/"),
        "/en/": (200, HTML, page("English", ["/en/a", "/en/moved"])),
        "/en/a": (200, HTML, page("A")),
        "/en/moved": (301, HTML, "/fr/a"),
        "/fr/a": (200, HTML, page("French")),
    }
    with LocalSite(pages) as site:
        assert paths(crawl(site, "/start")) == ["en/", "en/a"]


@pytest.mark.parametrize(
    ("start", "scope"),
    [
        ("https://x.com/3/tutorial/", "/3/tutorial/"),
        ("https://x.com/learn", "/learn"),
        ("https://x.com/help/index.html", "/help/"),
        ("https://x.com", "/"),
        ("https://x.com/", "/"),
    ],
)
def test_path_scope(start, scope):
    assert path_scope(start) == scope


def test_in_scope():
    assert in_scope("https://x.com/learn/state", "/learn")
    assert in_scope("https://x.com/learn", "/learn")
    assert not in_scope("https://x.com/learning", "/learn")
    assert in_scope("https://x.com/3/tutorial", "/3/tutorial/")
    assert not in_scope("https://x.com/3/library/ssl.html", "/3/tutorial/")
    assert in_scope("https://x.com/anything", "/")


# ---------------------------------------------------------------------
# PDF and DOCX files of the website (decision 0025)
# ---------------------------------------------------------------------
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF_BODY = b"%PDF-1.7\n" + b"0" * 500
DOCX_BODY = b"PK\x03\x04" + b"0" * 500


def file_site():
    return {
        "/": (
            200,
            HTML,
            page(
                "Home",
                [
                    "/brochure.pdf",
                    "/terms.docx",
                    "/download?id=7",
                    "/fake.pdf",
                    "/big.pdf",
                    "https://cdn.example.com/price-list.pdf",
                    "/about",
                ],
            ),
        ),
        "/brochure.pdf": (200, PDF, PDF_BODY),
        "/terms.docx": (200, DOCX, DOCX_BODY),
        "/download?id=7": (200, "application/octet-stream", PDF_BODY),  # no .pdf: not counted
        "/fake.pdf": (200, PDF, b"<html>not a pdf</html>"),
        "/big.pdf": (200, PDF, b"%PDF-1.7\n" + b"0" * 5000),
        "/about": (200, HTML, page("About", ["/files/manual.pdf"])),
        "/files/manual.pdf": (200, "application/octet-stream", PDF_BODY),  # by its ending
    }


@override_settings(**FAST, CRAWL_MAX_FILE_BYTES=2000)
def test_pdf_and_docx_files_of_the_website_are_saved(caplog):
    caplog.set_level("INFO", logger="ingestion.crawl")
    with LocalSite(file_site()) as site:
        pages = crawl(site)

    by_path = {p.final_url.split(site.host, 1)[1]: p for p in pages}
    assert set(by_path) == {"/", "/about", "/brochure.pdf", "/terms.docx", "/files/manual.pdf"}
    assert by_path["/brochure.pdf"].content_type == PDF
    assert by_path["/brochure.pdf"].body == PDF_BODY
    assert by_path["/terms.docx"].content_type == DOCX
    assert by_path["/files/manual.pdf"].content_type == PDF  # octet-stream + ".pdf"
    # too big, not really a PDF, and another website's file: not saved, but counted
    assert "incl. 3 file(s)" in caplog.text
    assert "1 too big, 1 on other websites, 1 not a valid file" in caplog.text
    assert not any("cdn.example.com" in p.final_url for p in pages)


@override_settings(**FAST)
def test_files_count_toward_max_pages():
    with LocalSite(file_site()) as site:
        pages = crawl(site, max_pages=2)

    assert len(pages) == 2


@override_settings(**FAST)
def test_a_file_as_the_start_address_is_not_a_web_page():
    with LocalSite({"/brochure.pdf": (200, PDF, PDF_BODY)}) as site:
        with pytest.raises(CrawlError, match="not a web page"):
            crawl(site, "/brochure.pdf")


@override_settings(**FAST)
def test_files_follow_the_depth_limit():
    pages = {
        "/": (200, HTML, page("Home", ["/one"])),
        "/one": (200, HTML, page("One", ["/one/two"])),
        "/one/two": (200, HTML, page("Two", ["/one/two/deep.pdf"])),
        "/one/two/deep.pdf": (200, PDF, PDF_BODY),
    }
    with LocalSite(pages) as site:
        found = crawl(site, max_depth=2)

    assert "/one/two/deep.pdf" not in site.requests  # 3 clicks away
    assert all(p.content_type != PDF for p in found)
