"""Run one crawl in this process (B14 - Kiran).

Scrapy's engine (Twisted) can only be started once per process, so the Celery task starts
a new process for every crawl (ingestion/crawl.py):

    python -m ingestion.crawler.run /tmp/crawl-xyz/config.json

config.json: {"start_url", "max_pages", "max_depth", "out_dir", "js", "user_agent",
              "max_page_bytes", "max_file_bytes", "page_timeout", "max_seconds", "delay",
              "test_hosts"}
Writes into out_dir: pages/NNNNN.body, pages.jsonl (one line per page), result.json.
"""

from __future__ import annotations

import json
import sys

from scrapy.crawler import CrawlerProcess

from ingestion.crawler.spider import SiteSpider, make_abort_request


def crawl_settings(config: dict) -> dict:
    settings = {
        "BOT_NAME": "nexora",
        "USER_AGENT": config["user_agent"],
        "ROBOTSTXT_OBEY": True,
        "ROBOTSTXT_USER_AGENT": config["user_agent"].split("/", 1)[0],
        # Polite: one request at a time, 1 second apart, per website
        "CONCURRENT_REQUESTS": 1,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
        "DOWNLOAD_DELAY": config["delay"],
        "DOWNLOAD_DELAY_JITTER": 0,
        "AUTOTHROTTLE_ENABLED": False,
        # Limits
        "DOWNLOAD_TIMEOUT": config["page_timeout"],
        # The largest allowed download; each request sets its own limit (pages / files)
        "DOWNLOAD_MAXSIZE": max(config["max_page_bytes"], _max_file_bytes(config)),
        "DOWNLOAD_WARNSIZE": 0,
        "CLOSESPIDER_TIMEOUT": config["max_seconds"],
        "REDIRECT_MAX_TIMES": 5,
        "DEPTH_LIMIT": 0,  # the spider counts depth itself (nx_depth)
        # Breadth-first: the spider gives deeper pages a lower priority; FIFO within a depth
        "SCHEDULER_MEMORY_QUEUE": "scrapy.squeues.FifoMemoryQueue",
        "SCHEDULER_DISK_QUEUE": "scrapy.squeues.PickleFifoDiskQueue",
        "RETRY_TIMES": 1,
        # No cookies, no cache, no telnet; the worker's log only gets warnings
        "COOKIES_ENABLED": False,
        "HTTPCACHE_ENABLED": False,
        "TELNETCONSOLE_ENABLED": False,
        "LOG_LEVEL": "WARNING",
        "LOG_INSTALL_ROOT_HANDLER": True,
        # SSRF check on every request, before robots.txt and redirects are handled
        "DOWNLOADER_MIDDLEWARES": {"ingestion.crawler.spider.SafeUrlMiddleware": 50},
        "NEXORA_TEST_HOSTS": config.get("test_hosts") or [],
    }
    if config["js"]:
        settings.update(
            {
                "TWISTED_REACTOR": "twisted.internet.asyncioreactor.AsyncioSelectorReactor",
                "DOWNLOAD_HANDLERS": {
                    "http": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
                    "https": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
                },
                "PLAYWRIGHT_BROWSER_TYPE": "chromium",
                "PLAYWRIGHT_LAUNCH_OPTIONS": {"headless": True},
                "PLAYWRIGHT_DEFAULT_NAVIGATION_TIMEOUT": config["page_timeout"] * 1000,
                "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT": 1,
                "PLAYWRIGHT_ABORT_REQUEST": make_abort_request(set(config.get("test_hosts") or [])),
            }
        )
    return settings


def _max_file_bytes(config: dict) -> int:
    return int(config.get("max_file_bytes") or config["max_page_bytes"])


def main(config_path: str) -> int:
    with open(config_path, encoding="utf-8") as file:
        config = json.load(file)
    process = CrawlerProcess(crawl_settings(config))
    process.crawl(
        SiteSpider,
        start_url=config["start_url"],
        max_pages=config["max_pages"],
        max_depth=config["max_depth"],
        out_dir=config["out_dir"],
        js=config["js"],
        max_page_bytes=config["max_page_bytes"],
        max_file_bytes=_max_file_bytes(config),
    )
    process.start()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
