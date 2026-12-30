"""Gemini engine: reads difficult PDF pages (scans, tables, columns) with Google's Gemini
(B15 - Kiran), and describes pictures uploaded as knowledge (decision 0041).

How it works:
- Only the requested pages are sent, a few per call (GEMINI_PAGES_PER_CALL): they are cut out
  into a small PDF, so we only pay for those pages.
- Gemini writes each page out as Markdown, starting every page with a marker line
  (`=== PAGE n ===`). A plain-text answer (not JSON) keeps working when an answer is cut off:
  the pages before the cut are still usable.
- Every page is checked (see `flags`):
    missing            Gemini skipped the page
    empty              (almost) no text came back
    cut_off            the answer hit the output limit
    stopped_<reason>   Gemini stopped without an answer, e.g. stopped_recitation (its filter
                       against repeating published text word for word) or stopped_safety
    text_layer_differs the page also has a text layer, and Gemini's text does not contain most
                       of its words: Gemini may have changed or left out text
- Free tier: GEMINI_MIN_SECONDS_BETWEEN_CALLS spaces the calls out. "Too many requests",
  "service unavailable", timeouts and network errors are retried: after the pause Gemini asks
  for (RetryInfo), or 5, 10, 20, 40, 60 seconds. Every retry is logged as a warning.
- Big calls: Gemini (above all the free tier) may answer "overloaded" (503) or time out on
  several heavy pages at once (scans, big tables). A call with more than one page is then
  tried only once more, and split in halves, down to single pages, which get all retries.
  "Too many requests" (429) is about the rate, not the size: it is never split.
- A page's `seconds` is the time of the answering call only (no pauses or retries), so the
  evaluation compares reading speed, not free-tier waiting.

Keys and data:
- Development: the free Gemini API (GEMINI_API_KEY). On the free tier Google may use the data
  to improve its products: only public test documents, never client documents.
- Production: Vertex AI (GEMINI_USE_VERTEX=true, GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION,
  credentials from the server's Google service account): paid, not used for training, with
  in-region processing.
The key is read from the environment here, never passed through the job's config file.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from ingestion.extraction.base import IMAGE_TYPES, ExtractedPage, ExtractionError

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-3.1-flash-lite"
RETRY_CODES = {429, 500, 502, 503, 504}
RETRIES_BEFORE_SPLIT = 1  # a call with several pages: one more try, then split it


class _Overloaded(ExtractionError):
    """Gemini kept answering 5xx or timing out: the call may be too big."""


MARKER = re.compile(r"^\s*=+\s*PAGE\s+(\d+)\s*=+\s*$", re.MULTILINE | re.IGNORECASE)
WORD = re.compile(r"\w+", re.UNICODE)

PROMPT = """You turn document pages into text for a search index. The attached PDF has {count}
page(s). Write out every page, in order.

Rules:
- Start each page with a line exactly like `=== PAGE 1 ===` (numbered 1 to {count} in this
  PDF), then the page's text.
- Copy the text exactly as it is written, in its original language and script. Do not
  translate, summarise, shorten, correct or explain anything, and add nothing.
- Keep the reading order a person would use (columns: the whole left column, then the right).
- Headings as Markdown headings, lists as Markdown lists, tables as Markdown tables with every
  row and column.
- Text in pictures counts too: titles and product names on covers and banners, words in
  logos, diagrams, screenshots and photos. Write every word a reader can see.
- Text you cannot read: write [unreadable]. Write [no text] only if the page shows no words
  at all.
- Leave out nothing but page headers, footers and page numbers that repeat on every page.
"""

# Checking another engine's text (rich_first, when Gemini's first reading and the page's text
# layer disagree): Gemini sees the page and the other text, and corrects that text.
CHECK_PROMPT = """You check the text another program read from the attached PDF page. Compare it
with the page and write the corrected text of the page.

Rules:
- Start with the line `=== PAGE 1 ===`, then the page's text.
- The page is the truth. Keep the other program's words wherever the page shows them; fix
  only what is wrong, missing or in the wrong order.
- Copy exactly, in the original language and script. Do not translate, summarise, shorten,
  correct the author's wording or spelling, or add anything.
- Headings as Markdown headings, lists as Markdown lists, tables as Markdown tables.
- Text in pictures counts too (covers, banners, logos, diagrams): write every visible word.
- Text you cannot read: write [unreadable].

The other program's text:
<<<
{text}
>>>
"""
# Pictures as knowledge (decision 0041): what the picture shows, in words a visitor might
# use to ask for it, and every word written in it. One call per picture.
IMAGE_PROMPT = """You describe a picture for a company's search index, so that customers can
find it with their own words ("show me the menu", "photo of the shop", "floor plan").

Write, in this order, as Markdown:
1. A first line `Picture: ` followed by one short sentence saying what the picture is (for
   example a product photo, a menu, a price list, a map, a floor plan, a logo, a certificate,
   a poster, a screenshot, a chart).
2. `Shows:` 2-5 sentences about what can be seen: objects, products, places, colours, the
   kind of people (no names unless they are written in the picture), and what the picture
   is for.
3. `Search words:` a comma-separated list of 5-15 words or short phrases people might use
   to ask for this picture, in English and in the language of any text in the picture.
4. `Text in the picture:` every word a reader can see, copied exactly in its original
   language and script, tables as Markdown tables. Write [no text] if there is none.

Never guess who a person is. Do not invent details you cannot see.
"""
CHECK_TEXT_LIMIT = 20000  # characters of the other text sent along (a page rarely has more)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0  # includes "thinking" tokens: they are billed as output


class GeminiEngine:
    name = "gemini"

    def __init__(self, options: dict | None = None, client=None):
        options = options or {}
        self.model = options.get("gemini_model") or DEFAULT_MODEL
        self.pages_per_call = max(1, int(options.get("gemini_pages_per_call") or 5))
        self.min_interval = float(options.get("gemini_min_seconds_between_calls") or 0)
        self.max_retries = int(options.get("gemini_max_retries") or 5)
        self.timeout_seconds = float(options.get("gemini_timeout_seconds") or 180)
        self.max_output_tokens = int(options.get("gemini_max_output_tokens") or 32768)
        self.thinking_level = options.get("gemini_thinking_level") or None  # e.g. "minimal"
        # None = the model's default. Google advises its default for Gemini 3 models;
        # 0 can be tried for exact copying (compare both with the evaluation).
        temperature = options.get("gemini_temperature")
        self.temperature = None if temperature in (None, "") else float(temperature)
        self._client = client  # tests pass a fake client
        self._last_call: float | None = None

    def supports(self, file_type: str) -> bool:
        return file_type == "pdf" or file_type in IMAGE_TYPES

    def extract(
        self, path: Path, file_type: str, pages: list[int] | None = None
    ) -> list[ExtractedPage]:
        return self._extract(path, file_type, pages, tolerant=False)

    def extract_tolerant(self, path: Path, pages: list[int] | None = None) -> list[ExtractedPage]:
        """Like extract(), but a page Gemini could not read comes back empty with the flag
        `failed` instead of failing the whole document: the router then uses a backup."""
        return self._extract(path, "pdf", pages, tolerant=True)

    def _extract(
        self, path: Path, file_type: str, pages: list[int] | None, *, tolerant: bool
    ) -> list[ExtractedPage]:
        if file_type in IMAGE_TYPES:
            return [self.describe_image(path, file_type)]
        if file_type != "pdf":
            raise ExtractionError("This engine only reads PDF files and pictures.")
        import pymupdf

        try:
            document = pymupdf.open(path)
        except Exception as exc:
            raise ExtractionError("The PDF file could not be opened.") from exc
        with document:
            if document.needs_pass:
                raise ExtractionError("The PDF is protected with a password.")
            numbers = sorted(pages) if pages else list(range(1, document.page_count + 1))
            results: list[ExtractedPage] = []
            for start in range(0, len(numbers), self.pages_per_call):
                batch = numbers[start : start + self.pages_per_call]
                results += self._read_batch(document, batch, tolerant)
        return results

    def describe_image(self, path: Path, file_type: str) -> ExtractedPage:
        """A picture as text (decision 0041): what it shows, search words, its text."""
        text, usage, reason, seconds = self._call(
            path.read_bytes(), 1, IMAGE_PROMPT, mime_type=IMAGE_TYPES[file_type]
        )
        markdown = _unwrap(text.strip())
        flags = []
        if len(markdown) < 10:
            flags.append("empty")
        if reason not in {"STOP", "MAX_TOKENS", ""}:
            flags.append(f"stopped_{reason.lower()}")
            logger.warning("Gemini gave no usable description of a picture: %s", reason)
        return ExtractedPage(
            None,
            markdown,
            self.name,
            seconds,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            flags=flags,
        )

    # ------------------------------------------------------------------ one call
    def _read_batch(self, document, numbers: list[int], tolerant=False) -> list[ExtractedPage]:
        try:
            return self._read_pages(document, numbers)
        except _Overloaded:
            if len(numbers) == 1:
                return self._failed(numbers, tolerant)
            half = (len(numbers) + 1) // 2
            logger.warning(
                "Gemini overloaded by %s pages at once; trying %s and %s pages",
                len(numbers),
                half,
                len(numbers) - half,
            )
            return self._read_batch(document, numbers[:half], tolerant) + self._read_batch(
                document, numbers[half:], tolerant
            )
        except ExtractionError:
            return self._failed(numbers, tolerant)

    def _failed(self, numbers: list[int], tolerant: bool) -> list[ExtractedPage]:
        if not tolerant:
            raise ExtractionError("The document reading service is not available.")
        logger.warning("Gemini could not read page(s) %s: a backup is used", numbers)
        return [ExtractedPage(n, "", self.name, 0.0, flags=["failed"]) for n in numbers]

    def check(self, path: Path, number: int, text: str) -> ExtractedPage:
        """Gemini compares another engine's text of one page with the page and corrects it.
        The result has the usual flags (e.g. text_layer_differs if it still disagrees) plus
        `checked`; on failure the flags are ["failed"]."""
        import pymupdf

        with pymupdf.open(path) as document:
            prompt = CHECK_PROMPT.format(text=text[:CHECK_TEXT_LIMIT])
            try:
                page = self._read_pages(document, [number], prompt=prompt)[0]
            except ExtractionError:
                return self._failed([number], tolerant=True)[0]
        page.flags = [*page.flags, "checked"]
        return page

    def _read_pages(self, document, numbers: list[int], prompt: str | None = None):
        import pymupdf

        part = pymupdf.open()
        for number in numbers:
            part.insert_pdf(document, from_page=number - 1, to_page=number - 1)
        data = part.tobytes(garbage=3, deflate=True)
        part.close()

        text, usage, reason, seconds = self._call(data, len(numbers), prompt)
        cut_off = reason == "MAX_TOKENS"
        stopped = reason not in {"STOP", "MAX_TOKENS", ""}

        found = _split_pages(text)
        if not found and text.strip() and len(numbers) == 1:
            found = {1: text.strip()}  # one page, but Gemini left out the marker line
        if stopped or (text.strip() and not found):
            logger.warning(
                "Gemini gave no usable text for page(s) %s: stopped with %s%s",
                numbers,
                reason or "no reason",
                "" if found else f"; answer starts {text.strip()[:80]!r}",
            )
        share = len(numbers)
        results = []
        for position, number in enumerate(numbers, start=1):
            markdown = found.get(position)
            flags = []
            if markdown is None:
                flags.append("missing")
                markdown = ""
            markdown = _unwrap(markdown)
            if len(markdown.replace("[no text]", "").strip()) < 10:
                flags.append("empty")
            if cut_off and position == max(found or {0: ""}):
                flags.append("cut_off")
            if stopped and not markdown.strip():
                flags.append(f"stopped_{reason.lower()}")
            layer = document[number - 1].get_text("text")
            if _differs_from_text_layer(markdown, layer):
                flags.append("text_layer_differs")
            results.append(
                ExtractedPage(
                    number,
                    markdown,
                    self.name,
                    seconds / share,
                    input_tokens=round(usage.input_tokens / share),
                    output_tokens=round(usage.output_tokens / share),
                    flags=flags,
                )
            )
        return results

    def _call(
        self,
        pdf_bytes: bytes,
        count: int,
        prompt: str | None = None,
        *,
        mime_type: str = "application/pdf",
    ) -> tuple[str, Usage, str, float]:
        from google.genai import errors, types

        client = self._get_client()
        config = types.GenerateContentConfig(
            temperature=self.temperature,
            max_output_tokens=self.max_output_tokens,
            http_options=types.HttpOptions(timeout=int(self.timeout_seconds * 1000)),
        )
        if self.thinking_level:
            config.thinking_config = types.ThinkingConfig(thinking_level=self.thinking_level)
        contents = [
            types.Part.from_bytes(data=pdf_bytes, mime_type=mime_type),
            prompt or PROMPT.format(count=count),
        ]
        # Several pages: overload answers get one more try only, then the call is split
        size_limit = RETRIES_BEFORE_SPLIT if count > 1 else self.max_retries
        overloads = 0
        for attempt in range(self.max_retries + 1):
            self._wait_for_turn()
            started = time.perf_counter()
            try:
                response = client.models.generate_content(
                    model=self.model, contents=contents, config=config
                )
            except errors.APIError as exc:
                if exc.code not in RETRY_CODES:
                    logger.warning("Gemini answered %s: %s", exc.code, _message(exc))
                    raise ExtractionError("The document reading service is not available.") from exc
                problem = f"answered {exc.code} ({_message(exc)})"
                pause = _retry_delay(exc, attempt)
                overloaded = exc.code != 429
            except Exception as exc:
                if not _is_network_error(exc):
                    raise
                problem, pause, overloaded = type(exc).__name__, min(60, 5 * 2**attempt), True
            else:
                return (*_answer(response), time.perf_counter() - started)
            if overloaded:
                overloads += 1
                if overloads > size_limit:
                    if count > 1:
                        raise _Overloaded("The document reading service is not available.")
                    break
            if attempt == self.max_retries:
                break
            logger.warning(
                "Gemini %s; retry %s of %s in %ss", problem, attempt + 1, self.max_retries, pause
            )
            time.sleep(pause)
        raise ExtractionError("The document reading service is not available.")

    def _wait_for_turn(self) -> None:
        if self._last_call is not None:
            wait = self._last_call + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        self._last_call = time.monotonic()

    def _get_client(self):
        if self._client is None:
            from google import genai

            if os.environ.get("GEMINI_USE_VERTEX", "").lower() in {"1", "true", "yes"}:
                self._client = genai.Client(
                    vertexai=True,
                    project=os.environ.get("GOOGLE_CLOUD_PROJECT") or None,
                    location=os.environ.get("GOOGLE_CLOUD_LOCATION") or None,
                )
            else:
                key = os.environ.get("GEMINI_API_KEY", "").strip()
                if not key:
                    # A setup mistake, not a problem with the client's file: fail loudly
                    raise RuntimeError(
                        "GEMINI_API_KEY is not set (or set GEMINI_USE_VERTEX=true for Vertex AI)."
                    )
                self._client = genai.Client(api_key=key)
        return self._client


# ---------------------------------------------------------------------- helpers
def _answer(response) -> tuple[str, Usage, str]:
    """(text, tokens, why Gemini stopped: STOP, MAX_TOKENS, RECITATION, SAFETY, ...)."""
    meta = getattr(response, "usage_metadata", None)
    usage = Usage(
        input_tokens=getattr(meta, "prompt_token_count", 0) or 0,
        output_tokens=(getattr(meta, "candidates_token_count", 0) or 0)
        + (getattr(meta, "thoughts_token_count", 0) or 0),
    )
    candidates = getattr(response, "candidates", None) or []
    reason = str(getattr(candidates[0], "finish_reason", "") or "") if candidates else ""
    if not candidates:  # the request itself was blocked
        feedback = getattr(response, "prompt_feedback", None)
        reason = str(getattr(feedback, "block_reason", "") or "BLOCKED")
    reason = reason.rsplit(".", 1)[-1].upper()  # "FinishReason.STOP" -> "STOP"
    return (response.text or ""), usage, reason


def _message(exc) -> str:
    """Gemini's own short explanation of an error, for the log."""
    text = " ".join(str(getattr(exc, "message", "") or exc).split())
    return text[:160] or "no message"


def _retry_delay(exc, attempt: int) -> float:
    """The pause Gemini asks for ("retryDelay": "37s"), else 5, 10, 20, 40, 60 seconds."""
    fallback = min(60, 5 * 2**attempt)
    try:
        for detail in (exc.details or {}).get("error", {}).get("details", []):
            if str(detail.get("@type", "")).endswith("RetryInfo"):
                return min(120.0, float(str(detail.get("retryDelay", "")).rstrip("s")) + 1)
    except (AttributeError, TypeError, ValueError):
        pass
    return fallback


def _is_network_error(exc: Exception) -> bool:
    """Timeouts and connection problems of the HTTP client (or the OS): worth a retry."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return type(exc).__module__.split(".")[0] in {"httpx", "httpx2", "httpcore", "httpcore2"}


def _split_pages(text: str) -> dict[int, str]:
    """{position in the small PDF: text} from the answer's `=== PAGE n ===` markers."""
    found: dict[int, str] = {}
    matches = list(MARKER.finditer(text))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        found.setdefault(int(match.group(1)), text[match.end() : end].strip())
    return found


def _unwrap(markdown: str) -> str:
    """Models sometimes wrap the whole answer in ```markdown fences: remove them."""
    text = markdown.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


def _differs_from_text_layer(markdown: str, layer: str) -> bool:
    """True when the page has a real text layer and Gemini's text misses most of its words."""
    expected = Counter(word.lower() for word in WORD.findall(layer))
    if sum(expected.values()) < 20:  # no real text layer (scan): nothing to compare
        return False
    got = Counter(word.lower() for word in WORD.findall(markdown))
    kept = sum(min(count, got[word]) for word, count in expected.items())
    return kept / sum(expected.values()) < 0.6
