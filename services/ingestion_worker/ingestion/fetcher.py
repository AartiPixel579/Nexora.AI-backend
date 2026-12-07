"""Fetching web pages (B14 - Kiran).

PR 1: fetch_start_page() fetches only the source's own URL. PR 2 replaces it with the
Scrapy crawler (links, depth, robots.txt, JavaScript pages), which uses the same
Page type and the same safety rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urljoin

import httpx
from django.conf import settings

from ingestion.url_safety import Resolver, UnsafeUrlError, check_url, resolve_host

REDIRECT_CODES = {301, 302, 303, 307, 308}


class CrawlError(Exception):
    """The crawl failed. The message is shown to the client as status_detail: keep it plain."""


@dataclass(frozen=True)
class Page:
    url: str  # the URL we asked for
    final_url: str  # after redirects
    status_code: int
    content_type: str
    body: bytes
    fetched_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def fetch_start_page(
    url: str,
    crawl: dict | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    resolve: Resolver = resolve_host,
) -> list[Page]:
    """Fetch the source's URL (following safe redirects). `crawl` is used from PR 2 on."""
    max_bytes = settings.CRAWL_MAX_PAGE_BYTES
    timeout = httpx.Timeout(settings.CRAWL_PAGE_TIMEOUT_SECONDS)
    headers = {"User-Agent": settings.CRAWL_USER_AGENT}

    with httpx.Client(
        transport=transport, timeout=timeout, headers=headers, follow_redirects=False
    ) as client:
        current = url
        for _ in range(settings.CRAWL_MAX_REDIRECTS + 1):
            try:
                check_url(current, resolve)
            except UnsafeUrlError as exc:
                raise CrawlError(str(exc)) from exc
            try:
                with client.stream("GET", current) as response:
                    if response.status_code in REDIRECT_CODES and "location" in response.headers:
                        current = urljoin(current, response.headers["location"])
                        continue
                    if response.status_code >= 400:
                        raise CrawlError(f"The website answered with HTTP {response.status_code}.")
                    body = _read_limited(response, max_bytes)
                    return [
                        Page(
                            url=url,
                            final_url=current,
                            status_code=response.status_code,
                            content_type=_content_type(response),
                            body=body,
                        )
                    ]
            except httpx.TimeoutException as exc:
                raise CrawlError("The website took too long to answer.") from exc
            except httpx.HTTPError as exc:
                raise CrawlError("The website could not be reached.") from exc
        raise CrawlError("The website redirected too many times.")


def _read_limited(response: httpx.Response, max_bytes: int) -> bytes:
    declared = response.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise CrawlError("The page is larger than the allowed size.")
    chunks, size = [], 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > max_bytes:
            raise CrawlError("The page is larger than the allowed size.")
        chunks.append(chunk)
    return b"".join(chunks)


def _content_type(response: httpx.Response) -> str:
    value = response.headers.get("content-type", "application/octet-stream")
    return value.split(";", 1)[0].strip().lower() or "application/octet-stream"
