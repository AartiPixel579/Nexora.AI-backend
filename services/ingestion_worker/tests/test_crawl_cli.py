"""The manual crawl tool, with a fake crawl (no network, no browser)."""

from __future__ import annotations

import csv
from datetime import UTC, datetime

import pytest

from ingestion import crawl, crawl_cli
from ingestion.crawl_cli import folder_name, read_html
from ingestion.pages import CrawlError, Page

HTML = (
    "<html><head><title> Help &amp; support </title><style>p {color: red}</style>"
    "<script>var hidden = 'not counted';</script></head><body><nav>Home Docs</nav>"
    "<h1>Reset your password</h1><p>Open the account page and choose reset.</p>"
    "<noscript>Please enable JavaScript</noscript></body></html>"
)


def make_page(n: int, body: str = HTML, content_type="text/html; charset=utf-8", rendered=False):
    return Page(
        url=f"https://example.com/{n}",
        final_url=f"https://example.com/{n}/",
        status_code=200,
        content_type=content_type,
        body=body.encode(),
        fetched_at=datetime(2026, 12, 15, 10, 0, n, tzinfo=UTC),
        rendered=rendered,
    )


def test_visible_words_skip_scripts_styles_and_the_head():
    title, words = read_html(HTML.encode())
    assert title == "Help & support"
    # "Home Docs" + "Reset your password" + "Open the account page and choose reset."
    assert words == 2 + 3 + 7


def test_broken_html_still_counts_what_was_read():
    title, words = read_html(b"<html><title>X</title><p>one two three <b")
    assert title == "X" and words == 3


def test_folder_name_comes_from_the_url():
    assert folder_name("https://docs.python.org/fr/3/tutorial/") == "docs.python.org-fr-3-tutorial"
    assert folder_name("https://react.dev") == "react.dev"


def test_saves_pages_list_and_summary(tmp_path, monkeypatch, capsys):
    calls = []

    def fake_crawl(url, limits):
        calls.append((url, limits))
        yield make_page(1)
        yield make_page(2, rendered=True)
        yield make_page(3, body="<html><body><div id='root'></div></body></html>")
        yield make_page(4, body="plain text file", content_type="text/plain")

    monkeypatch.setattr(crawl, "crawl_site", fake_crawl)
    old = tmp_path / "example.com" / "pages" / "999.html"
    old.parent.mkdir(parents=True)
    old.write_text("from an earlier run")

    code = crawl_cli.main(
        ["https://example.com", "--max-pages", "4", "--max-depth", "1", "--out", str(tmp_path)]
    )

    assert code == 0
    assert calls == [("https://example.com", {"max_pages": 4, "max_depth": 1})]
    folder = tmp_path / "example.com"
    assert sorted(p.name for p in (folder / "pages").iterdir()) == [
        "001.html", "001.md", "002.html", "002.md", "003.html", "003.md", "004.txt",
    ]  # fmt: skip
    with (folder / "pages.csv").open(encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file))
    assert [r["rendered"] for r in rows] == ["no", "yes", "no", "no"]
    assert rows[0]["title"] == "Help & support" and rows[0]["words"] == "12"
    assert rows[0]["content_type"] == "text/html" and rows[0]["status"] == "200"

    summary = (folder / "summary.md").read_text("utf-8")
    assert "| Pages saved | 4 |" in summary
    assert "| Read with Chromium (JavaScript) | 1 |" in summary
    assert "text/html: 3, text/plain: 1" in summary
    assert "- 003 https://example.com/3/ (0 words)" in summary
    # The test pages are tiny, so their clean text is too short to keep (0019: under 50 words)
    assert "| Clean text (0019) | empty: 3; median 0 words per kept page |" in summary
    assert [r["text_method"] for r in rows] == ["empty", "empty", "empty", ""]
    assert "Saved:" in capsys.readouterr().out


def test_a_failed_crawl_is_reported(tmp_path, monkeypatch):
    def failing(url, limits):
        raise CrawlError("No pages could be read from the website.")
        yield  # a generator, like the real crawl

    monkeypatch.setattr(crawl, "crawl_site", failing)
    code = crawl_cli.main(["https://example.com", "--out", str(tmp_path), "--name", "fails"])

    assert code == 1
    summary = (tmp_path / "fails" / "summary.md").read_text("utf-8")
    assert "**Failed:** No pages could be read from the website." in summary
    assert "| Pages saved | 0 |" in summary


def test_page_limit_is_checked(tmp_path):
    with pytest.raises(SystemExit):
        crawl_cli.main(["https://example.com", "--max-pages", "500", "--out", str(tmp_path)])


def test_clean_text_is_saved_next_to_the_page(tmp_path, monkeypatch):
    long_page = (
        "<html><head><title>Help</title></head><body><nav>Home Shop Careers</nav><main>"
        "<h1>Reset your password</h1>"
        + "<p>Open the account page and choose reset.</p>" * 12
        + "</main><footer>Privacy Imprint</footer></body></html>"
    )

    def fake_crawl(url, limits):
        yield make_page(1, body=long_page)

    monkeypatch.setattr(crawl, "crawl_site", fake_crawl)
    crawl_cli.main(["https://example.com", "--out", str(tmp_path), "--name", "help"])

    markdown = (tmp_path / "help" / "pages" / "001.md").read_text("utf-8")
    assert markdown.startswith("# Reset your password")
    assert "Careers" not in markdown and "Imprint" not in markdown
    assert "| Clean text (0019) | rules: 1; median 87 words per kept page |" in (
        tmp_path / "help" / "summary.md"
    ).read_text("utf-8")
