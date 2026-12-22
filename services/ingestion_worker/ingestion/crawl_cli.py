"""Crawl one public website and save what the crawler fetched (B14 follow-up - Kiran).

For manual checks only: the real crawl runs in the Celery task (ingestion/pipeline.py).

    python -m ingestion.crawl_cli https://docs.python.org/3/tutorial/ [--max-pages 15]
                                  [--max-depth 2] [--out local-documents/crawl] [--name python]

Saves into <out>/<name>/ (the folder is emptied first):
- pages/001.html ...  each fetched page, as the crawler got it (after JavaScript if rendered)
- pages/001.md ...    its clean text (decision 0019, ingestion/web_text.py)
- pages.csv           number, url, final_url, status, content_type, rendered (Chromium used),
                      bytes, words (visible text without scripts, styles and tags), title,
                      text_method (rules | trafilatura | empty), text_words, fetched_at
- summary.md          totals: pages, Chromium pages, time, sizes, status codes, content types

Uses the same crawler, limits and safety checks as the task (settings from the environment,
CRAWL_*). Public websites only: the pages are kept in the git-ignored test folder.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import time
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from ingestion.crawler.spider import path_scope
from ingestion.web_text import page_to_text

COLUMNS = [
    "number", "url", "final_url", "status", "content_type", "rendered", "bytes", "words",
    "title", "text_method", "text_words", "fetched_at",
]  # fmt: skip
EXTENSIONS = {"text/html": ".html", "application/xhtml+xml": ".html", "text/plain": ".txt"}


class VisibleText(HTMLParser):
    """Collects the page title and the text a reader would see (no script/style/template)."""

    HIDDEN = {"script", "style", "noscript", "template", "svg", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.in_title = False
        self.title = ""
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        elif tag in self.HIDDEN:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag in self.HIDDEN and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.hidden:
            self.parts.append(data)


def read_html(body: bytes) -> tuple[str, int]:
    """(title, number of visible words)."""
    parser = VisibleText()
    try:
        parser.feed(body.decode("utf-8", errors="replace"))
        parser.close()
    except Exception:  # broken HTML: count what was read so far
        pass
    title = " ".join(parser.title.split())
    return title, len(" ".join(parser.parts).split())


def folder_name(url: str) -> str:
    parts = urlsplit(url)
    raw = f"{parts.hostname or 'site'}{parts.path}"
    return re.sub(r"[^A-Za-z0-9.]+", "-", raw).strip("-.")[:80] or "site"


def save_crawl(pages, folder: Path) -> dict:
    """Write the pages, pages.csv and return the totals for summary.md."""
    if folder.exists():
        shutil.rmtree(folder)
    (folder / "pages").mkdir(parents=True)
    rows = []
    for number, page in enumerate(pages, start=1):
        mime = page.content_type.split(";")[0].strip().lower()
        name = f"{number:03d}{EXTENSIONS.get(mime, '.bin')}"
        (folder / "pages" / name).write_bytes(page.body)
        title, words = read_html(page.body) if name.endswith(".html") else ("", 0)
        text = (
            page_to_text(page.body, page_address=page.final_url) if name.endswith(".html") else None
        )
        if text is not None:
            (folder / "pages" / f"{number:03d}.md").write_text(text.markdown, encoding="utf-8")
        rows.append(
            {
                "number": number,
                "url": page.url,
                "final_url": page.final_url,
                "status": page.status_code,
                "content_type": mime,
                "rendered": "yes" if page.rendered else "no",
                "bytes": len(page.body),
                "words": words,
                "title": title,
                "text_method": text.method if text else "",
                "text_words": text.words if text else 0,
                "fetched_at": page.fetched_at.isoformat(),
            }
        )
    with (folder / "pages.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return {"rows": rows}


def summarise(url: str, limits: dict, seconds: float, rows: list[dict], error: str = "") -> str:
    lines = [
        f"# Crawl of {url}",
        "",
        f"Limits: max_pages {limits['max_pages']}, max_depth {limits['max_depth']}; "
        f"section: pages under `{path_scope(url)}` (closest pages first).",
        "",
    ]
    if error:
        lines += [f"**Failed:** {error}", ""]
    count = len(rows)
    rendered = sum(1 for r in rows if r["rendered"] == "yes")
    html = [
        r for r in rows if r["content_type"] in EXTENSIONS and r["content_type"] != "text/plain"
    ]
    words = sorted(r["words"] for r in html)
    lines += [
        "| | |",
        "|---|---|",
        f"| Pages saved | {count} |",
        f"| Read with Chromium (JavaScript) | {rendered} |",
        (
            f"| Whole crawl | {seconds:.1f} s ({seconds / count:.2f} s per page) |"
            if count
            else f"| Whole crawl | {seconds:.1f} s |"
        ),
        f"| Size | {sum(r['bytes'] for r in rows) / 1024:.0f} KB in total |",
        f"| Visible words per HTML page | median {words[len(words) // 2] if words else 0}, "
        f"min {words[0] if words else 0}, max {words[-1] if words else 0} |",
        f"| Status codes | {_counts(r['status'] for r in rows)} |",
        f"| Content types | {_counts(r['content_type'] for r in rows)} |",
        f"| Clean text (0019) | {_counts(r['text_method'] for r in html)}; median "
        f"{_median([r['text_words'] for r in html if r['text_method'] != 'empty'])} words per kept "
        "page |",
        "",
        "Pages with fewer than 50 visible words (empty, blocked or JavaScript-only?):",
    ]
    thin = [r for r in html if r["words"] < 50]
    lines += [f"- {r['number']:03d} {r['final_url']} ({r['words']} words)" for r in thin] or [
        "- none"
    ]
    lines += [
        "",
        "Visible words = all visible text, menus and footers included; clean text = what B16",
        "will cut into chunks (pages/NNN.md).",
    ]
    return "\n".join(lines) + "\n"


def _median(values: list[int]) -> int:
    values = sorted(values)
    return values[len(values) // 2] if values else 0


def _counts(values) -> str:
    return ", ".join(f"{k}: {v}" for k, v in sorted(Counter(values).items(), key=str)) or "-"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Crawl a public website and save the pages.")
    parser.add_argument("url")
    parser.add_argument("--max-pages", type=int, default=15)
    parser.add_argument("--max-depth", type=int, default=2)
    parser.add_argument("--out", type=Path, default=Path("local-documents/crawl"))
    parser.add_argument("--name", help="folder name (default: from the URL)")
    args = parser.parse_args(argv)
    if not 1 <= args.max_pages <= 200:
        parser.error("--max-pages must be between 1 and 200")

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()
    from ingestion.crawl import crawl_site
    from ingestion.pages import CrawlError

    limits = {"max_pages": args.max_pages, "max_depth": args.max_depth}
    folder = args.out / (args.name or folder_name(args.url))
    print(f"Crawling {args.url} ({limits['max_pages']} pages, depth {limits['max_depth']}) ...")
    started = time.monotonic()
    error = ""
    try:
        rows = save_crawl(crawl_site(args.url, limits), folder)["rows"]
    except CrawlError as exc:
        error = str(exc)
        rows = []
        folder.mkdir(parents=True, exist_ok=True)
    summary = summarise(args.url, limits, time.monotonic() - started, rows, error)
    (folder / "summary.md").write_text(summary, encoding="utf-8")
    print(summary + f"\nSaved: {folder}")
    return 1 if error else 0


if __name__ == "__main__":
    raise SystemExit(main())
