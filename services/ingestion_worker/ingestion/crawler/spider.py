"""The Scrapy spider that crawls one client website (B14 - Kiran).

Rules (docs/decisions/0006-ingestion-worker.md):
- same website only (the start URL's host, with or without "www.")
- the start page's section (pages under its folder: /3/tutorial/ -> /3/tutorial/..., / = the
  whole website) is crawled; a page outside it is saved only when a section page links to it
  from its main content (not menus, header, footer, sidebars), and nothing is followed from it
- at most `max_pages` HTML pages, at most `max_depth` link clicks from the start URL; the
  closest pages first (breadth-first), so a small page budget is not spent deep in a footer link
- bot-protection pages ("Client Challenge", "Just a moment...") are never saved; if the start
  page is one, the crawl fails with a plain message (we do not try to get around them)
- robots.txt is respected, one request at a time, 1 second apart
- every request (pages, redirects, robots.txt, and everything the browser loads) must pass
  the SSRF check in ingestion/url_safety.py
- a page with almost no text but with scripts is read again with headless Chromium
  (scrapy-playwright), because its content is built by JavaScript
- PDF and DOCX files linked from the website's pages are saved too (decision 0025): same
  website and section rules as pages, each counts as one page toward max_pages, at most
  max_file_bytes each, nothing is followed from them; files on other websites are not read

No Django here: this file runs in the crawler process.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import scrapy
from scrapy.exceptions import (
    CannotResolveHostError,
    CloseSpider,
    DownloadCancelledError,
    DownloadTimeoutError,
    IgnoreRequest,
)
from scrapy.linkextractors import IGNORED_EXTENSIONS, LinkExtractor

from ingestion.url_safety import UnsafeUrlError, check_url

HTML_TYPES = {"text/html", "application/xhtml+xml"}
# Files of the website that are read too (0025): content type -> kind, and how each starts
PDF_TYPE = "application/pdf"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FILE_TYPES = {PDF_TYPE: "pdf", DOCX_TYPE: "docx"}
FILE_EXTENSIONS = {".pdf": PDF_TYPE, ".docx": DOCX_TYPE}
FILE_MAGIC = {PDF_TYPE: b"%PDF-", DOCX_TYPE: b"PK\x03\x04"}
# Scrapy's link extractor skips these endings; PDF and DOCX links are wanted now
SKIPPED_EXTENSIONS = [e for e in IGNORED_EXTENSIONS if e not in {"pdf", "docx"}]
ERROR_STATUSES = list(range(400, 600))
# A page with less visible text than this, but with scripts, is read again with the browser
JS_TEXT_THRESHOLD = 200
VISIBLE_TEXT = (
    "//body//text()[not(ancestor::script) and not(ancestor::style) and not(ancestor::noscript)"
    " and not(ancestor::template)]"
)


# The page's main content; without one, links in menus, header, footer and sidebars are left out
MAIN_CONTENT = ["//main", "//article", "//*[@role='main']"]
PAGE_FRAME = [
    "//nav", "//header", "//footer", "//aside",
    "//*[@role='navigation' or @role='banner' or @role='contentinfo' or @role='complementary']",
]  # fmt: skip
# Bot-protection walls (Cloudflare, Fastly, Akamai, captcha pages ...)
CHALLENGE_TITLES = (
    "client challenge", "just a moment", "attention required", "verify you are human",
    "are you a robot", "checking your browser", "access denied", "request blocked",
    "pardon our interruption", "security check",
)  # fmt: skip
CHALLENGE_MARKERS = (
    b"challenge-platform", b"cf-chl", b"cdn-cgi/challenge", b"/_fs-ch-", b"captcha-delivery",
    b"_incapsula_resource", b"perimeterx", b"px-captcha",
)  # fmt: skip
CHALLENGE_MAX_BYTES = 60_000  # real pages that only mention these words are larger
BLOCKED_MESSAGE = (
    "The website blocks automated reading (bot protection). Allow NexoraBot in the website's "
    "protection settings, or upload the content as documents."
)


def site_key(host: str) -> str:
    host = (host or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


class UnsafeRequest(IgnoreRequest):
    """The request was stopped by the SSRF check."""


class SafeUrlMiddleware:
    """Downloader middleware: checks every request Scrapy sends, including redirects."""

    def __init__(self, test_hosts: set[str]):
        self.test_hosts = test_hosts

    @classmethod
    def from_crawler(cls, crawler):
        return cls(set(crawler.settings.getlist("NEXORA_TEST_HOSTS")))

    def process_request(self, request, spider=None):
        if urlsplit(request.url).netloc in self.test_hosts:
            return None  # only tests use this (a local test website)
        try:
            check_url(request.url)
        except UnsafeUrlError as exc:
            raise UnsafeRequest(str(exc)) from exc
        return None


def make_abort_request(test_hosts: set[str]):
    """For the browser: block images/fonts/media and every address that is not public."""

    def abort_request(request) -> bool:
        if request.resource_type in {"image", "media", "font"}:
            return True
        if urlsplit(request.url).netloc in test_hosts:
            return False
        if request.url.startswith(("data:", "blob:", "about:")):
            return False
        try:
            check_url(request.url)
        except UnsafeUrlError:
            return True
        return False

    return abort_request


class SiteSpider(scrapy.Spider):
    name = "nexora_site"

    def __init__(
        self,
        start_url: str,
        max_pages: int,
        max_depth: int,
        out_dir: str,
        js: bool,
        max_page_bytes: int = 5 * 1024 * 1024,
        max_file_bytes: int = 20 * 1024 * 1024,
    ):
        super().__init__()
        self.max_page_bytes = int(max_page_bytes)
        self.max_file_bytes = int(max_file_bytes)
        self.start_url = start_url
        self.max_pages = int(max_pages)
        self.max_depth = int(max_depth)
        self.js = js
        self.site = site_key(urlsplit(start_url).hostname or "")
        # Only pages under the start page's folder; set again from the start page's final URL
        # (after redirects). "/" = the whole website. (0006, amended)
        self.scope = path_scope(start_url)
        self.out = Path(out_dir)
        (self.out / "pages").mkdir(parents=True, exist_ok=True)
        self.index = (self.out / "pages.jsonl").open("a", encoding="utf-8")
        self.saved = 0
        self.start_error: str | None = None
        self.links = LinkExtractor(
            canonicalize=True, unique=True, deny_extensions=SKIPPED_EXTENSIONS
        )
        self.main_links = LinkExtractor(
            canonicalize=True,
            unique=True,
            restrict_xpaths=MAIN_CONTENT,
            deny_extensions=SKIPPED_EXTENSIONS,
        )
        self.frame_links = LinkExtractor(
            canonicalize=True,
            unique=True,
            restrict_xpaths=PAGE_FRAME,
            deny_extensions=SKIPPED_EXTENSIONS,
        )
        self.blocked = 0
        # Files (0025): read, too big, on another website, not really a PDF/DOCX
        self.files = {"saved": 0, "too_big": 0, "outside": 0, "invalid": 0}

    # ---------------------------------------------------------------- start
    async def start(self):
        yield scrapy.Request(
            self.start_url,
            callback=self.parse_page,
            errback=self.failed,
            # 4xx/5xx reach parse_page (to report them); redirects are still followed
            meta={
                "nx_depth": 0,
                "nx_start": True,
                "handle_httpstatus_list": ERROR_STATUSES,
                "download_maxsize": self.max_page_bytes,
            },
        )

    # ---------------------------------------------------------------- pages
    def parse_page(self, response):
        meta = response.meta
        if meta.get("nx_start") and response.status >= 400:
            self.start_error = f"The website answered with HTTP {response.status}."
            return
        if response.status >= 400:
            return

        content_type = _content_type(response)
        file_type = None if meta.get("nx_start") else website_file_type(response, content_type)
        if file_type is not None:
            yield from self._save_file(response, file_type)
            return
        if content_type not in HTML_TYPES:
            if meta.get("nx_start"):
                self.start_error = "The address is not a web page."
            return
        if not self._same_site(response.url):
            return  # redirected to another website
        if is_challenge(response):
            if meta.get("nx_start"):
                self.start_error = BLOCKED_MESSAGE
            self.blocked += 1
            return  # never saved, never read with the browser
        if meta.get("nx_start"):
            self.scope = path_scope(response.url)
        elif not meta.get("nx_outside") and not in_scope(response.url, self.scope):
            return  # redirected out of the start page's section

        if self.js and not meta.get("playwright") and needs_browser(response):
            yield response.request.replace(
                url=response.url,
                callback=self.parse_page,
                errback=self.render_failed,
                dont_filter=True,
                meta={**meta, "playwright": True, "nx_plain": response},
            )
            return

        yield from self._save_and_follow(
            response, content_type, rendered=bool(meta.get("playwright"))
        )

    def render_failed(self, failure):
        """The browser could not read the page: keep the plain version."""
        plain = failure.request.meta.get("nx_plain")
        if plain is not None:
            yield from self._save_and_follow(plain, _content_type(plain), rendered=False)

    def _save_and_follow(self, response, content_type: str, rendered: bool):
        if self.saved >= self.max_pages:
            raise CloseSpider("max_pages")
        self._save(response, content_type, rendered)

        depth = response.meta.get("nx_depth", 0)
        if depth >= self.max_depth or response.meta.get("nx_outside"):
            return  # nothing is followed from a page outside the section
        content = self._content_urls(response)
        for link in self.links.extract_links(response):
            if self.saved >= self.max_pages:
                return
            if urlsplit(link.url).scheme not in {"http", "https"}:
                continue
            looks_like_file = file_type_from_address(link.url) is not None
            if not self._same_site(link.url):
                if looks_like_file:
                    self.files["outside"] += 1  # 0025: files of other websites are not read
                continue
            inside = in_scope(link.url, self.scope)
            if not inside and link.url not in content:
                continue  # outside the section and only in a menu, header, footer or sidebar
            yield scrapy.Request(
                link.url,
                callback=self.parse_page,
                errback=self.failed,
                # Closest pages first: depth 1 before depth 2 ... (breadth-first); the FIFO
                # queues (run.py) keep page order within one depth
                priority=-(depth + 1),
                meta={
                    "nx_depth": depth + 1,
                    "nx_outside": not inside,
                    "nx_file": looks_like_file,
                    "download_maxsize": (
                        self.max_file_bytes if looks_like_file else self.max_page_bytes
                    ),
                },
            )

    def _save_file(self, response, file_type: str):
        """A PDF or DOCX of the website (0025): saved like a page, nothing followed."""
        if not self._same_site(response.url):
            self.files["outside"] += 1  # redirected to another website
            return
        if len(response.body) > self.max_file_bytes:
            self.files["too_big"] += 1
            return
        if not response.body.startswith(FILE_MAGIC[file_type]):
            self.files["invalid"] += 1
            return
        if self.saved >= self.max_pages:
            raise CloseSpider("max_pages")
        self._save(response, file_type, rendered=False)
        self.files["saved"] += 1
        yield from ()

    def _content_urls(self, response) -> set[str]:
        """Links in the page's main content: <main>/<article>, or else everything outside the
        page frame (menus, header, footer, sidebars)."""
        if response.xpath(" | ".join(MAIN_CONTENT)):
            return {link.url for link in self.main_links.extract_links(response)}
        frame = {link.url for link in self.frame_links.extract_links(response)}
        return {link.url for link in self.links.extract_links(response)} - frame

    def _save(self, response, content_type: str, rendered: bool) -> None:
        self.saved += 1
        name = f"{self.saved:05d}.body"
        (self.out / "pages" / name).write_bytes(response.body)
        record = {
            "url": (response.meta.get("redirect_urls") or [response.url])[0],
            "final_url": response.url,
            "status_code": response.status,
            "content_type": content_type,
            "file": name,
            "rendered": rendered,
            "fetched_at": datetime.now(UTC).isoformat(),
        }
        self.index.write(json.dumps(record) + "\n")
        self.index.flush()

    def failed(self, failure):
        if failure.request.meta.get("nx_start"):
            self.start_error = start_error_message(failure)
        elif (
            failure.request.meta.get("nx_file")
            and isinstance(failure.value, DownloadCancelledError)
            and "max size" in str(failure.value)
        ):
            self.files["too_big"] += 1

    def _same_site(self, url: str) -> bool:
        return site_key(urlsplit(url).hostname or "") == self.site

    def closed(self, reason):
        self.index.close()
        result = {
            "reason": reason,
            "saved": self.saved,
            "start_error": self.start_error,
            "blocked": self.blocked,
            "files": self.files,
        }
        (self.out / "result.json").write_text(json.dumps(result), encoding="utf-8")


def path_scope(url: str) -> str:
    """The section a crawl stays in: the start page's folder.
    /3/tutorial/ -> /3/tutorial/, /learn -> /learn, /help/index.html -> /help/, / -> /"""
    path = urlsplit(url).path or "/"
    if not path.endswith("/") and "." in path.rsplit("/", 1)[1]:
        path = path[: path.rfind("/") + 1]  # a file: its folder
    return path


def in_scope(url: str, scope: str) -> bool:
    path = urlsplit(url).path or "/"
    if scope == "/":
        return True
    folder = scope.rstrip("/")
    return path == folder or path.startswith(folder + "/")


def is_challenge(response) -> bool:
    """A bot-protection wall instead of the page (small page with a known title or marker)."""
    if len(response.body) > CHALLENGE_MAX_BYTES:
        return False
    title = " ".join(response.xpath("//title//text()").getall()).strip().lower()
    if any(title.startswith(t) for t in CHALLENGE_TITLES):
        return True
    return any(marker in response.body for marker in CHALLENGE_MARKERS)


def needs_browser(response) -> bool:
    """Little visible text but scripts on the page: the content is probably built by JS."""
    text = "".join(response.xpath(VISIBLE_TEXT).getall())
    if len(" ".join(text.split())) >= JS_TEXT_THRESHOLD:
        return False
    return bool(response.xpath("//script"))


def start_error_message(failure) -> str:
    """A plain sentence for the client about why the start page could not be read."""
    exc = failure.value
    if isinstance(exc, UnsafeRequest):
        return str(exc)
    if isinstance(exc, IgnoreRequest):
        if "robots.txt" in str(exc):
            return "The website's robots.txt does not allow reading this page."
        return "The page could not be read."
    if isinstance(exc, DownloadCancelledError) and "max size" in str(exc):
        return "The page is larger than the allowed size."
    if isinstance(exc, DownloadTimeoutError):
        return "The website took too long to answer."
    if isinstance(exc, CannotResolveHostError):
        return "The website's name could not be found."
    return "The website could not be reached."


def file_type_from_address(url: str) -> str | None:
    """The file's content type from its address ending (.pdf, .docx), else None."""
    path = urlsplit(url).path.lower()
    for ending, content_type in FILE_EXTENSIONS.items():
        if path.endswith(ending):
            return content_type
    return None


def website_file_type(response, content_type: str) -> str | None:
    """PDF or DOCX content type of a response, else None. Servers that send a general type
    (application/octet-stream, binary/octet-stream) count by the address ending."""
    if content_type in FILE_TYPES:
        return content_type
    if content_type in {
        "application/octet-stream",
        "binary/octet-stream",
        "application/x-download",
    }:
        return file_type_from_address(response.url)
    return None


def _content_type(response) -> str:
    value = response.headers.get(b"Content-Type", b"application/octet-stream").decode("latin-1")
    return value.split(";", 1)[0].strip().lower() or "application/octet-stream"
