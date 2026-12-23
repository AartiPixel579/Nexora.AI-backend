"""Turn one crawled web page into clean Markdown (decision 0019; B14 follow-up - Kiran).

    text = page_to_text(page.body, page_address=page.final_url)   # HTML Scrapy already downloaded
    text.markdown, text.title, text.words, text.method   # method: rules | trafilatura | empty

1. Own rules: drop scripts, styles, menus, header, footer, sidebars, forms, buttons, hidden
   parts and cookie/consent banners; take the largest <main>, <article> or role="main"
   element; convert it to Markdown with markdownify (headings, lists, tables, code blocks;
   images as text only). Links keep their address as [words](https://...) (0025): made
   absolute with the page's address, http/https only, at most MAX_LINK_CHARS characters;
   any other link (javascript:, mailto:, tel:, "#top", too long) keeps only its words.
2. trafilatura as the backup when the page has no such element or the rules found under
   MIN_WORDS words (without link addresses). It only ever gets HTML we already have: never
   a URL (0019: robots.txt, domain limits and the private-IP check stay in the Scrapy
   crawler). Its text has no link addresses, so the page's own links (outside the dropped
   page frame, same rules as above, at least two words) are put back: the first time a
   link's words appear in the text they become [words](address). Words that point to two
   different addresses stay plain. Example: a list of PDF forms on a page without <main>.
3. Under MIN_WORDS words after both: the page is "empty" (markdown "") and left out of the
   chunks (B16).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import trafilatura
from lxml import etree
from lxml import html as lxml_html
from markdownify import markdownify

MIN_WORDS = 50
# Never part of the text
DROP = (
    "//script | //style | //noscript | //template | //svg | //iframe | //object | //canvas"
    " | //nav | //header | //footer | //aside | //form | //button | //select | //dialog"
    " | //*[@role='navigation' or @role='banner' or @role='contentinfo' or @role='search'"
    " or @role='complementary' or @role='dialog' or @role='alertdialog']"
    " | //*[@hidden] | //*[@aria-hidden='true']"
)
MAIN_CONTENT = "//main | //article | //*[@role='main']"
# Cookie / consent banners are often plain <div>s: small elements with one of these in id/class
BANNER = re.compile(r"cookie|consent|gdpr|cmp-|onetrust|didomi|usercentrics", re.IGNORECASE)
BANNER_MAX_CHARS = 1500
# Anchor symbols next to headings ("¶" in Sphinx docs, "#" in many others)
ANCHOR_SYMBOLS = {"¶", "#", "§", "🔗", "∞"}
WORD = re.compile(r"\w+")
MAX_LINK_CHARS = 300  # longer addresses are kept as words only (0025)
# The address part of a Markdown link: "[words](https://...)" -> "(https://...)"
LINK_TARGET = re.compile(r"\]\((?:https?://)[^)\s]*\)")
# A whole Markdown link with an address, to leave existing links alone
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\((?:https?://)[^)\s]*\)")
MIN_LINK_WORDS = 2  # "Home", "here", "PDF": too common to find the right place in the text


@dataclass(frozen=True)
class PageText:
    markdown: str
    title: str
    words: int
    method: str  # "rules" | "trafilatura" | "empty"


def page_to_text(body: bytes | str, *, page_address: str | None = None) -> PageText:
    """page_address: the page's own address, to make its links absolute (0025). Without it,
    only links that are already absolute keep their address."""
    tree = _parse(body)
    if tree is None:
        return PageText("", "", 0, "empty")
    title = _title(tree)

    rules = _own_rules(tree, page_address)
    if rules is not None and count_words(rules) >= MIN_WORDS:
        return PageText(rules, title, count_words(rules), "rules")

    backup = _with_links(_trafilatura(body), _page_links(tree))
    candidates = [("trafilatura", backup), ("rules", rules or "")]
    method, markdown = max(candidates, key=lambda c: count_words(c[1]))
    if count_words(markdown) < MIN_WORDS:
        return PageText("", title, count_words(markdown), "empty")
    return PageText(markdown, title, count_words(markdown), method)


def count_words(text: str) -> int:
    """Words a reader sees: link addresses are not counted (0025)."""
    return len(WORD.findall(LINK_TARGET.sub("]", text or "")))


# ------------------------------------------------------------------------- own rules
def _parse(body: bytes | str):
    try:
        return lxml_html.document_fromstring(body)  # bytes: honours <meta charset>
    except (etree.ParserError, ValueError):
        return None


def _title(tree) -> str:
    for xpath in ("//title", "//h1"):
        found = tree.xpath(xpath)
        if found:
            text = " ".join(found[0].text_content().split())
            if text:
                return text
    return ""


def _own_rules(tree, page_address: str | None = None) -> str | None:
    """Markdown of the page's main content, or None when it has no main-content element."""
    for element in tree.xpath(DROP):
        _remove(element)
    keep = set(tree.xpath(MAIN_CONTENT + " | //*[.//main or .//article or .//*[@role='main']]"))
    for element in tree.xpath("//*[@id or @class]"):
        marks = f"{element.get('id', '')} {element.get('class', '')}"
        if (
            element not in keep  # never the main content or what holds it
            and BANNER.search(marks)
            and len(element.text_content()) <= BANNER_MAX_CHARS
        ):
            _remove(element)
    for anchor in tree.xpath("//a"):
        if anchor.text_content().strip() in ANCHOR_SYMBOLS:
            _remove(anchor)
        else:
            _link_address(anchor, page_address)

    candidates = [e for e in tree.xpath(MAIN_CONTENT) if e.getparent() is not None]
    if not candidates:
        return None
    main = max(candidates, key=lambda e: len(e.text_content()))
    return to_markdown(etree.tostring(main, encoding="unicode", method="html"))


def _link_address(anchor, page_address: str | None) -> None:
    """Keep a link's address only when it is a usable web address; otherwise only its words."""
    href = (anchor.get("href") or "").strip()
    if href.startswith("#"):
        href = ""  # a jump within the same page: nothing to open
    address = urljoin(page_address, href) if page_address and href else href
    parts = urlsplit(address)
    usable = (
        parts.scheme in {"http", "https"}
        and parts.netloc
        and len(address) <= MAX_LINK_CHARS
        and not any(char.isspace() for char in address)
        and ")" not in address  # would end the Markdown link early
    )
    for name in list(anchor.attrib):
        del anchor.attrib[name]
    if usable:
        anchor.set("href", address)


def _page_links(tree) -> dict[str, str]:
    """Words -> address of the links left after the own rules (page frame already dropped,
    addresses already checked by _link_address). Words with two different addresses are
    left out: we could not tell which one is meant."""
    links: dict[str, str] = {}
    unclear: set[str] = set()
    for anchor in tree.xpath("//a[@href]"):
        words = " ".join(anchor.text_content().split())
        if len(WORD.findall(words)) < MIN_LINK_WORDS or "[" in words or "]" in words:
            continue
        address = anchor.get("href")
        if links.get(words, address) != address:
            unclear.add(words)
        links[words] = address
    return {words: address for words, address in links.items() if words not in unclear}


def _with_links(markdown: str, links: dict[str, str]) -> str:
    """Make the first plain mention of each link's words a Markdown link (longest first, so
    "Form for CGHS card" is not taken by a shorter link inside it)."""
    for words in sorted(links, key=len, reverse=True):
        spaces = r"\s+".join(re.escape(part) for part in words.split())
        pattern = re.compile(rf"(?<![\w\[]){spaces}(?![\w\]])")
        taken = [m.span() for m in MARKDOWN_LINK.finditer(markdown)]
        for match in pattern.finditer(markdown):
            start, end = match.span()
            if any(a <= start < b for a, b in taken):
                continue  # already inside a link
            markdown = f"{markdown[:start]}[{words}]({links[words]}){markdown[end:]}"
            break
    return markdown


def _remove(element) -> None:
    if element.getparent() is not None:
        element.drop_tree()  # keeps the text that followed the element


def to_markdown(fragment: str) -> str:
    markdown = markdownify(
        fragment,
        heading_style="ATX",
        bullets="-",
        strip=["img"],  # image text only; links: [words](address) when they have one
        code_language="",
        escape_misc=False,
    )
    return _tidy(markdown)


def _tidy(markdown: str) -> str:
    lines = [line.rstrip() for line in markdown.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ------------------------------------------------------------------------ trafilatura
def _trafilatura(body: bytes | str) -> str:
    """Only HTML we already have: trafilatura never gets a URL and never fetches anything."""
    html = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    markdown = trafilatura.extract(
        html,
        output_format="markdown",
        include_tables=True,
        include_formatting=True,
        include_links=False,
        include_images=False,
        include_comments=False,
        deduplicate=False,
    )
    return _tidy(markdown or "")
