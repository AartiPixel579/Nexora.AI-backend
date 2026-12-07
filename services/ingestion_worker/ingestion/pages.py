"""What a crawl produces (B14 - Kiran).

Kept free of Django, because the crawler runs in its own process (ingestion/crawler/).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime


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
    rendered: bool = False  # True = read with the browser (JavaScript page)
