"""Cut the Markdown of a document or web page into chunks for embeddings (B16 - Kiran).

    chunks = split_markdown(markdown, title="Refund policy")
    chunk.content      the Markdown of the chunk (what the answer quotes)
    chunk.embed_text   title and section path + content (what is embedded, 0017)
    chunk.section      ("Refunds", "Returns"): the headings above the chunk
    chunk.page_start / page_end   PDF pages (from B15's <!-- page N --> markers), None for
                                  DOCX and web pages

Rules:
- A new heading starts a new chunk, so a chunk stays in one section; a section smaller than
  `min_tokens` is joined with the next one instead of becoming a tiny chunk.
- Within a section, paragraphs, lists, tables and code blocks are added until `max_tokens`.
  A table or code block is never cut in the middle unless it alone is too large: then a table
  is split by rows (its header row repeated) and code by lines.
- A paragraph that alone is too large is split by sentences (., !, ?, Hindi danda), then by
  words. When a section continues in a new chunk, the last sentences of the previous chunk
  (up to `overlap_tokens`) are repeated at its start.
- Fill-in lines of forms (_____, ....., \\_\\_\\_ from Docling) are shortened to "___".

Token counts are estimates (Gemini's tokenizer is not available offline): about 4 characters
per token for Latin text and 2 for other scripts (Devanagari, Arabic, CJK...), so Hindi chunks
get fewer characters. gemini-embedding-001 takes 2,048 tokens: the defaults stay far below.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_TOKENS = 450
MIN_TOKENS = 80
OVERLAP_TOKENS = 60

PAGE_MARKER = re.compile(r"^<!-- page (\d+) -->\s*$")
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
TABLE_ROW = re.compile(r"^\s*\|")
TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
LIST_ITEM = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
# Fill-in lines: 5+ underscores, escaped underscores, dots, dashes or ellipses
FILL_IN = re.compile(r"(?:\\_){5,}|_{5,}|\.{5,}|…{3,}|(?<![|:-])-{5,}(?![|:-])")
SENTENCE_END = re.compile(r"(?<=[.!?।॥。！？])\s+")
LATIN = re.compile(r"[A-Za-z0-9À-ɏ]")


@dataclass
class Block:
    text: str
    kind: str  # heading | paragraph | list | table | code
    section: tuple[str, ...]
    page: int | None
    level: int = 0  # heading level


@dataclass
class MarkdownChunk:
    content: str
    section: tuple[str, ...]
    page_start: int | None
    page_end: int | None
    index: int = 0
    title: str = ""
    tokens: int = 0

    @property
    def embed_text(self) -> str:
        path = " › ".join(p for p in (self.title, *self.section) if p)
        return f"{path}\n\n{self.content}" if path else self.content


@dataclass
class _Draft:
    blocks: list[Block] = field(default_factory=list)
    tokens: int = 0

    def add(self, block: Block) -> None:
        self.blocks.append(block)
        self.tokens = estimate_tokens(self.text)

    @property
    def text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)


def estimate_tokens(text: str) -> int:
    """~4 characters per token for Latin letters and digits, ~2 for other scripts."""
    letters = [c for c in text if c.isalnum()]
    latin = sum(1 for c in letters if LATIN.match(c))
    other = len(letters) - latin
    symbols = sum(1 for c in text if not c.isalnum() and not c.isspace())
    return max(1, round(latin / 4 + other / 2 + symbols / 2)) if text.strip() else 0


def clean_markdown(markdown: str) -> str:
    lines = []
    for line in markdown.replace("\r\n", "\n").split("\n"):
        if TABLE_SEPARATOR.match(line) and "|" in line:
            lines.append(line)
        else:
            lines.append(FILL_IN.sub("___", line).rstrip())
    return "\n".join(lines)


def parse_blocks(markdown: str) -> list[Block]:
    blocks: list[Block] = []
    headings: list[tuple[int, str]] = []
    page: int | None = None
    lines = clean_markdown(markdown).split("\n")
    i = 0

    def section() -> tuple[str, ...]:
        return tuple(text for _, text in headings)

    while i < len(lines):
        line = lines[i]
        marker = PAGE_MARKER.match(line.strip())
        if marker:
            page = int(marker.group(1))
            i += 1
            continue
        if not line.strip():
            i += 1
            continue

        heading = HEADING.match(line)
        if heading:
            level, text = len(heading.group(1)), heading.group(2).strip()
            headings = [(lv, t) for lv, t in headings if lv < level] + [(level, text)]
            blocks.append(Block(line.strip(), "heading", section(), page, level))
            i += 1
            continue

        if FENCE.match(line):
            fence = FENCE.match(line).group(1)
            body = [line]
            i += 1
            while i < len(lines):
                body.append(lines[i])
                i += 1
                if lines[i - 1].strip().startswith(fence):
                    break
            blocks.append(Block("\n".join(body), "code", section(), page))
            continue

        if TABLE_ROW.match(line):
            rows = []
            while i < len(lines) and TABLE_ROW.match(lines[i]):
                rows.append(lines[i].rstrip())
                i += 1
            blocks.append(Block("\n".join(rows), "table", section(), page))
            continue

        kind = "list" if LIST_ITEM.match(line) else "paragraph"
        body = []
        while i < len(lines) and lines[i].strip():
            if body and (
                HEADING.match(lines[i])
                or FENCE.match(lines[i])
                or TABLE_ROW.match(lines[i])
                or PAGE_MARKER.match(lines[i].strip())
            ):
                break
            body.append(lines[i].rstrip())
            i += 1
        blocks.append(Block("\n".join(body), kind, section(), page))
    return blocks


def split_markdown(
    markdown: str,
    *,
    title: str = "",
    max_tokens: int = MAX_TOKENS,
    min_tokens: int = MIN_TOKENS,
    overlap_tokens: int = OVERLAP_TOKENS,
) -> list[MarkdownChunk]:
    pieces: list[Block] = []
    for block in parse_blocks(markdown):
        # Prose is cut a little smaller, so the overlap still fits in front of the next piece
        budget = max_tokens - overlap_tokens if block.kind == "paragraph" else max_tokens
        pieces.extend(_fit(block, max(budget, max_tokens // 2)))

    drafts: list[_Draft] = []
    current = _Draft()
    for block in pieces:
        new_section = block.kind == "heading"
        too_big = estimate_tokens(f"{current.text}\n\n{block.text}") > max_tokens
        if current.blocks and ((new_section and current.tokens >= min_tokens) or too_big):
            finished = current
            current = _Draft()
            # Headings at the end belong to what follows, not to the finished chunk
            while finished.blocks and finished.blocks[-1].kind == "heading":
                current.blocks.insert(0, finished.blocks.pop())
            finished.tokens = estimate_tokens(finished.text)
            current.tokens = estimate_tokens(current.text)
            if finished.blocks:
                drafts.append(finished)
                if too_big and not new_section and not current.blocks:
                    room = max_tokens - block_tokens(block)
                    overlap = _overlap(finished, block, overlap_tokens, room)
                    if overlap:
                        current.add(overlap)
        current.add(block)
    if current.blocks and any(b.kind != "heading" for b in current.blocks):
        last = drafts[-1] if drafts else None
        joined = f"{last.text}\n\n{current.text}" if last else ""
        if last and current.tokens < min_tokens and estimate_tokens(joined) <= max_tokens:
            for block in current.blocks:  # a tiny end is joined with the chunk before it
                last.add(block)
        else:
            drafts.append(current)

    chunks = []
    for draft in drafts:
        content = "\n\n".join(b.text for b in draft.blocks).strip()
        if not content:
            continue
        pages = [b.page for b in draft.blocks if b.page is not None]
        first = next((b for b in draft.blocks if b.kind != "heading"), draft.blocks[0])
        chunks.append(
            MarkdownChunk(
                content=content,
                section=first.section,
                page_start=min(pages) if pages else None,
                page_end=max(pages) if pages else None,
                index=len(chunks),
                title=title,
                tokens=estimate_tokens(content),
            )
        )
    return chunks


def block_tokens(block: Block) -> int:
    return estimate_tokens(block.text)


def _overlap(draft: _Draft, following: Block, overlap_tokens: int, room: int) -> Block | None:
    """The last sentences of the previous chunk (same section, prose only)."""
    last = draft.blocks[-1]
    if last.kind != "paragraph" or overlap_tokens <= 0 or last.section != following.section:
        return None
    taken: list[str] = []
    for sentence in reversed(SENTENCE_END.split(last.text.strip())):
        if estimate_tokens(" ".join([sentence, *taken])) > min(overlap_tokens, room):
            break
        taken.insert(0, sentence)
    if not taken or len(taken) == len(SENTENCE_END.split(last.text.strip())):
        return None  # nothing, or the whole paragraph again
    return Block(" ".join(taken), "paragraph", last.section, last.page)


# ------------------------------------------------------------------ blocks too large
def _fit(block: Block, max_tokens: int) -> list[Block]:
    if estimate_tokens(block.text) <= max_tokens:
        return [block]
    if block.kind == "table":
        return _split_table(block, max_tokens)
    if block.kind == "code":
        return _split_lines(block, max_tokens, code=True)
    if block.kind == "list":
        return _split_lines(block, max_tokens, code=False)
    return [_copy(block, text) for text in _split_prose(block.text, max_tokens)]


def _split_table(block: Block, max_tokens: int) -> list[Block]:
    rows = block.text.split("\n")
    header = rows[:2] if len(rows) > 1 and TABLE_SEPARATOR.match(rows[1]) else rows[:1]
    body = rows[len(header) :]
    parts, current = [], list(header)
    for row in body:
        if len(current) > len(header) and estimate_tokens("\n".join([*current, row])) > max_tokens:
            parts.append("\n".join(current))
            current = list(header)
        current.append(row)
    parts.append("\n".join(current))
    return [_copy(block, part) for part in parts]


def _split_lines(block: Block, max_tokens: int, code: bool) -> list[Block]:
    lines = block.text.split("\n")
    fence_open, fence_close = "", ""
    if code and FENCE.match(lines[0]):
        fence_open, lines = lines[0], lines[1:]
        fence_close = "```"
        if lines and FENCE.match(lines[-1]):
            fence_close, lines = lines[-1], lines[:-1]
    budget = max_tokens - (estimate_tokens(fence_open + fence_close) if code else 0)
    parts, current = [], []
    for line in lines:
        if current and estimate_tokens("\n".join([*current, line])) > budget:
            parts.append(current)
            current = []
        current.append(line)
    if current:
        parts.append(current)
    result = []
    for part in parts:
        text = "\n".join(part)
        if code and fence_open:
            text = f"{fence_open}\n{text}\n{fence_close}"
        if estimate_tokens(text) > max_tokens and not code:
            result.extend(_copy(block, t) for t in _split_prose(text, max_tokens))
        else:
            result.append(_copy(block, text))
    return result


def _split_prose(text: str, max_tokens: int) -> list[str]:
    parts, current = [], []
    for sentence in SENTENCE_END.split(text.strip()):
        for piece in _words(sentence, max_tokens):
            if current and estimate_tokens(" ".join([*current, piece])) > max_tokens:
                parts.append(" ".join(current))
                current = []
            current.append(piece)
    if current:
        parts.append(" ".join(current))
    return parts


def _words(sentence: str, max_tokens: int) -> list[str]:
    if estimate_tokens(sentence) <= max_tokens:
        return [sentence]
    pieces, current = [], []
    for word in sentence.split():
        if current and estimate_tokens(" ".join([*current, word])) > max_tokens:
            pieces.append(" ".join(current))
            current = []
        current.append(word)
    if current:
        pieces.append(" ".join(current))
    return pieces


def _copy(block: Block, text: str) -> Block:
    return Block(text, block.kind, block.section, block.page, block.level)
