"""Crawl a client's website from the Celery task (B14 - Kiran).

Starts ingestion/crawler/run.py in a new process (Scrapy can only run once per process),
waits for it, then hands the pages over one by one, so large crawls are never all in memory.

    for page in crawl_site(url, {"max_pages": 200, "max_depth": 10}):
        ...

Raises CrawlError (plain message for the client) when nothing could be read.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from django.conf import settings

from ingestion.pages import CrawlError, Page
from ingestion.url_safety import UnsafeUrlError, check_url

logger = logging.getLogger("ingestion.crawl")

DEFAULT_LIMITS = {"max_pages": 200, "max_depth": 10}
# The platform's limits (decision 0025, core.yaml CrawlSettings): kept here too, whatever
# core sends
PAGES_RANGE = (1, 1000)
DEPTH_RANGE = (2, 10)
EXTRA_SECONDS = 60  # time for the crawler process to start and stop


def crawl_site(
    url: str, crawl: dict | None, *, test_hosts: list[str] | None = None
) -> Iterator[Page]:
    """Yield the pages of the website. `test_hosts` is only for tests (a local test site)."""
    if not test_hosts:
        try:
            check_url(url)  # fail fast, before starting a process
        except UnsafeUrlError as exc:
            raise CrawlError(str(exc)) from exc

    limits = crawl_limits(crawl)
    with tempfile.TemporaryDirectory(prefix="crawl-") as work:
        out = Path(work)
        config = {
            "start_url": url,
            "max_pages": limits["max_pages"],
            "max_depth": limits["max_depth"],
            "out_dir": str(out),
            "js": settings.CRAWL_JS_ENABLED,
            "user_agent": settings.CRAWL_USER_AGENT,
            "max_page_bytes": settings.CRAWL_MAX_PAGE_BYTES,
            "max_file_bytes": settings.CRAWL_MAX_FILE_BYTES,
            "page_timeout": settings.CRAWL_PAGE_TIMEOUT_SECONDS,
            "max_seconds": settings.CRAWL_MAX_SECONDS,
            "delay": settings.CRAWL_REQUEST_DELAY_SECONDS,
            "test_hosts": test_hosts or [],
        }
        config_path = out / "config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")

        _run_crawler(config_path)
        result = _read_result(out)
        files = result.get("files") or {}
        logger.info(
            "Crawl finished: %s page(s) incl. %s file(s), reason %s, %s bot-protection page(s)"
            " skipped; files not read: %s too big, %s on other websites, %s not a valid file",
            result.get("saved"),
            files.get("saved", 0),
            result.get("reason"),
            result.get("blocked", 0),
            files.get("too_big", 0),
            files.get("outside", 0),
            files.get("invalid", 0),
        )
        if result.get("start_error"):
            raise CrawlError(result["start_error"])
        if not result.get("saved"):
            raise CrawlError("No pages could be read from the website.")

        with (out / "pages.jsonl").open(encoding="utf-8") as index:
            for line in index:
                record = json.loads(line)
                yield Page(
                    url=record["url"],
                    final_url=record["final_url"],
                    status_code=record["status_code"],
                    content_type=record["content_type"],
                    body=(out / "pages" / record["file"]).read_bytes(),
                    fetched_at=datetime.fromisoformat(record["fetched_at"]),
                    rendered=record["rendered"],
                )


def crawl_limits(crawl: dict | None) -> dict:
    """The source's limits from core, kept inside the platform's ranges (0025)."""
    limits = {**DEFAULT_LIMITS, **(crawl or {})}
    return {
        "max_pages": _within(limits["max_pages"], PAGES_RANGE, DEFAULT_LIMITS["max_pages"]),
        "max_depth": _within(limits["max_depth"], DEPTH_RANGE, DEFAULT_LIMITS["max_depth"]),
    }


def _within(value, bounds: tuple[int, int], default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, bounds[0]), bounds[1])


def _run_crawler(config_path: Path) -> None:
    command = [sys.executable, "-m", "ingestion.crawler.run", str(config_path)]
    process = subprocess.Popen(
        command,
        cwd=settings.BASE_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        output, _ = process.communicate(timeout=settings.CRAWL_MAX_SECONDS + EXTRA_SECONDS)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        process.communicate()
        raise CrawlError("Reading the website took too long.") from exc
    finally:
        if process.poll() is None:  # e.g. Celery's time limit interrupted us
            process.kill()
            process.wait()

    if output.strip():
        logger.info("Crawler output:\n%s", output.strip()[-4000:])
    if process.returncode != 0:
        logger.error("Crawler process failed with exit code %s", process.returncode)
        raise CrawlError("Something went wrong while reading the website. Please try again later.")


def _read_result(out: Path) -> dict:
    try:
        return json.loads((out / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
