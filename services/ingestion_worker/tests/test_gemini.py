"""The Gemini engine with a fake Gemini client (no key, no network, no cost)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from google.genai import errors

from ingestion.extraction import gemini_engine
from ingestion.extraction.base import Engine, ExtractedPage, ExtractionError
from ingestion.extraction.engines import load_engine
from ingestion.extraction.gemini_engine import GeminiEngine, _split_pages
from ingestion.extraction.pymupdf_engine import PyMuPDFEngine
from ingestion.extraction.router import extract_document
from tests.documents import PARAGRAPH, digital_page, make_pdf, scanned_page, table_page


def answer(text: str, tokens_in=1000, tokens_out=400, thoughts=100, finish="STOP"):
    return SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=tokens_in,
            candidates_token_count=tokens_out,
            thoughts_token_count=thoughts,
        ),
        candidates=[SimpleNamespace(finish_reason=finish)],
    )


def pages_answer(count: int, text=lambda n: f"Text of page {n}, refund within 14 days.") -> str:
    return "\n".join(f"=== PAGE {n} ===\n{text(n)}" for n in range(1, count + 1))


class FakeModels:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def generate_content(self, *, model, contents, config):
        import pymupdf

        pdf = contents[0].inline_data.data
        with pymupdf.open(stream=pdf, filetype="pdf") as part:
            self.calls.append({"model": model, "pages": part.page_count, "config": config})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(part_pages=self.calls[-1]["pages"]) if callable(reply) else reply


class FakeClient:
    def __init__(self, *replies):
        self.models = FakeModels(replies)


def auto(part_pages):
    """A fake answer with one page of text for every page Gemini was sent."""
    return answer(pages_answer(part_pages))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(gemini_engine.time, "sleep", slept.append)
    return slept


def test_engine_is_registered_and_reads_pdf_and_pictures():
    engine = load_engine("gemini")
    assert isinstance(engine, Engine)
    assert engine.supports("pdf") and not engine.supports("docx")
    assert engine.supports("png") and engine.supports("jpeg") and engine.supports("webp")
    assert not engine.supports("csv")
    with pytest.raises(ExtractionError):
        engine.extract("x.docx", "docx")


def test_only_the_requested_pages_are_sent_in_small_batches(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", *([scanned_page] * 7))
    client = FakeClient(auto, auto)
    engine = GeminiEngine({"gemini_pages_per_call": 5, "gemini_model": "m1"}, client=client)

    pages = engine.extract(path, "pdf", [7, 2, 3, 4, 5, 6])

    assert [call["pages"] for call in client.models.calls] == [5, 1]
    assert {call["model"] for call in client.models.calls} == {"m1"}
    assert [p.number for p in pages] == [2, 3, 4, 5, 6, 7]
    assert pages[0].markdown == "Text of page 1, refund within 14 days."  # 1st page of call 1
    assert pages[-1].markdown == "Text of page 1, refund within 14 days."  # only page of call 2
    assert all(p.engine == "gemini" and not p.flags for p in pages)


def test_tokens_are_shared_out_per_page_and_thinking_counts_as_output(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page)
    client = FakeClient(answer(pages_answer(2), tokens_in=1000, tokens_out=400, thoughts=100))

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert [(p.input_tokens, p.output_tokens) for p in pages] == [(500, 250), (500, 250)]


def test_missing_empty_and_cut_off_pages_are_flagged(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page, scanned_page)
    text = "=== PAGE 1 ===\n[no text]\n=== PAGE 2 ===\nThe refund is paid within fourt"
    client = FakeClient(answer(text, finish="FinishReason.MAX_TOKENS"))

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert pages[0].flags == ["empty"]
    assert pages[1].flags == ["cut_off"]
    assert pages[2].flags == ["missing", "empty"]


def test_text_that_does_not_match_the_text_layer_is_flagged(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", digital_page, digital_page)
    good = f"# Refund policy\n\n{PARAGRAPH}"
    changed = "# Refunds\n\nWe refund quickly. Ask support if anything is unclear."
    client = FakeClient(answer(f"=== PAGE 1 ===\n{good}\n=== PAGE 2 ===\n{changed}"))

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert pages[0].flags == []
    assert pages[1].flags == ["text_layer_differs"]


def test_markdown_fences_around_a_page_are_removed():
    found = _split_pages("=== PAGE 1 ===\n```markdown\n| a | b |\n```\n=== page 2 ===\nHello")
    assert found == {1: "```markdown\n| a | b |\n```", 2: "Hello"}
    assert gemini_engine._unwrap(found[1]) == "| a | b |"


def test_busy_service_is_retried_with_growing_pauses(tmp_path, no_sleep):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    busy = errors.ClientError(429, {"error": {"code": 429, "message": "slow down"}})
    unavailable = errors.ServerError(503, {"error": {"code": 503, "message": "busy"}})
    client = FakeClient(busy, unavailable, auto)

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert pages[0].markdown.startswith("Text of page 1")
    assert no_sleep == [5, 10]


def test_the_pause_gemini_asks_for_is_used(tmp_path, no_sleep):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    retry_info = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "37s"}
    busy = errors.ClientError(
        429, {"error": {"code": 429, "message": "quota", "details": [retry_info]}}
    )

    GeminiEngine(client=FakeClient(busy, auto)).extract(path, "pdf")

    assert no_sleep == [38.0]  # 37 s + 1 s margin


def test_timeouts_and_network_errors_are_retried(tmp_path, no_sleep, caplog):
    import httpx2

    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    timeout = httpx2.ReadTimeout("The read operation timed out")
    client = FakeClient(timeout, ConnectionError("reset"), auto)

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert pages[0].markdown.startswith("Text of page 1")
    assert no_sleep == [5, 10]
    assert "Gemini ReadTimeout; retry 1 of 5 in 5s" in caplog.text


def test_programming_errors_are_not_retried(tmp_path, no_sleep):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    with pytest.raises(KeyError):
        GeminiEngine(client=FakeClient(KeyError("bug"))).extract(path, "pdf")
    assert no_sleep == []


def test_page_seconds_count_only_the_answering_call(tmp_path, monkeypatch):
    clock = iter([10.0, 12.0])  # the call itself took 2 s, whatever the pauses before it
    monkeypatch.setattr(gemini_engine.time, "perf_counter", lambda: next(clock))
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page)

    pages = GeminiEngine(client=FakeClient(auto)).extract(path, "pdf")

    assert [p.seconds for p in pages] == [1.0, 1.0]


def test_other_errors_and_too_many_retries_fail_the_document(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    bad_request = errors.ClientError(400, {"error": {"code": 400, "message": "bad"}})
    with pytest.raises(ExtractionError, match="not available"):
        GeminiEngine(client=FakeClient(bad_request)).extract(path, "pdf")

    busy = errors.ClientError(429, {"error": {"code": 429, "message": "slow down"}})
    engine = GeminiEngine({"gemini_max_retries": 2}, client=FakeClient(busy, busy, busy))
    with pytest.raises(ExtractionError, match="not available"):
        engine.extract(path, "pdf")


def test_calls_are_spaced_out_for_the_free_tier(tmp_path, monkeypatch, no_sleep):
    clock = iter([100.0, 101.0, 108.0])
    monkeypatch.setattr(gemini_engine.time, "monotonic", lambda: next(clock))
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page)
    engine = GeminiEngine(
        {"gemini_pages_per_call": 1, "gemini_min_seconds_between_calls": 7},
        client=FakeClient(auto, auto),
    )

    engine.extract(path, "pdf")

    assert no_sleep == [6.0]  # the 2nd call waited until 7 s after the 1st


def test_settings_reach_the_request(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    client = FakeClient(auto)
    engine = GeminiEngine(
        {"gemini_thinking_level": "minimal", "gemini_temperature": "0"}, client=client
    )

    engine.extract(path, "pdf")

    config = client.models.calls[0]["config"]
    assert config.temperature == 0
    assert str(config.thinking_config.thinking_level).lower().endswith("minimal")


def test_without_a_key_the_setup_error_is_clear(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_USE_VERTEX", raising=False)
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        GeminiEngine().extract(path, "pdf")


def test_hybrid_sends_only_difficult_pages_to_gemini(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", digital_page, table_page, scanned_page)
    client = FakeClient(auto)

    document = extract_document(
        path,
        "pdf",
        strategy="hybrid",
        fast=PyMuPDFEngine(),
        rich=GeminiEngine(client=client),
        max_pages=500,
    )

    assert [call["pages"] for call in client.models.calls] == [2]  # pages 2 and 3 only
    assert document.report()["pages_per_engine"] == {"pymupdf": 1, "gemini": 2}
    assert document.report()["input_tokens"] == 1000


def test_docx_goes_to_the_docx_engine_never_to_gemini(tmp_path):
    class FakeDocx:
        name = "fake_docx"

        def supports(self, file_type):
            return file_type == "docx"

        def extract(self, path, file_type, pages=None):
            return [ExtractedPage(None, "Word text", self.name, 0.1)]

    path = tmp_path / "a.docx"
    path.write_bytes(b"PK")
    client = FakeClient()

    document = extract_document(
        path,
        "docx",
        strategy="hybrid",
        fast=PyMuPDFEngine(),
        rich=GeminiEngine(client=client),
        docx=FakeDocx(),
        max_pages=500,
    )

    assert document.markdown == "Word text\n"
    assert client.models.calls == []


def test_an_overloaded_batch_is_split_down_to_single_pages(tmp_path, no_sleep, caplog):
    path = make_pdf(tmp_path / "a.pdf", *([scanned_page] * 4))
    overloaded = errors.ServerError(503, {"error": {"code": 503, "message": "model overloaded"}})
    # 4 pages: 503 twice -> split 2 + 2; first half 503 twice -> split 1 + 1; rest answers
    client = FakeClient(overloaded, overloaded, overloaded, overloaded, auto, auto, auto)

    pages = GeminiEngine({"gemini_pages_per_call": 4}, client=client).extract(path, "pdf")

    assert [call["pages"] for call in client.models.calls] == [4, 4, 2, 2, 1, 1, 2]
    assert [p.number for p in pages] == [1, 2, 3, 4]
    assert all(p.markdown.startswith("Text of page") for p in pages)
    assert "overloaded by 4 pages at once; trying 2 and 2 pages" in caplog.text
    assert "model overloaded" in caplog.text  # Gemini's own message is logged


def test_a_rate_limit_is_never_a_reason_to_split(tmp_path, no_sleep):
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page)
    busy = errors.ClientError(429, {"error": {"code": 429, "message": "slow down"}})
    client = FakeClient(busy, busy, busy, auto)

    GeminiEngine(client=client).extract(path, "pdf")

    assert [call["pages"] for call in client.models.calls] == [2, 2, 2, 2]


def test_a_single_page_that_stays_overloaded_fails_after_all_retries(tmp_path, no_sleep):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    overloaded = errors.ServerError(503, {"error": {"code": 503, "message": "overloaded"}})
    engine = GeminiEngine({"gemini_max_retries": 2}, client=FakeClient(*[overloaded] * 3))

    with pytest.raises(ExtractionError, match="not available"):
        engine.extract(path, "pdf")
    assert len(no_sleep) == 2


def test_tolerant_reading_flags_unreadable_pages_instead_of_failing(tmp_path, no_sleep):
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page)
    overloaded = errors.ServerError(503, {"error": {"code": 503, "message": "overloaded"}})
    # 2 pages: 503 twice -> split; page 1 answers, page 2 stays overloaded
    replies = [overloaded, overloaded, auto, *[overloaded] * 6]
    engine = GeminiEngine({"gemini_pages_per_call": 2}, client=FakeClient(*replies))

    pages = engine.extract_tolerant(path, [1, 2])

    assert pages[0].markdown.startswith("Text of page 1") and pages[0].flags == []
    assert (pages[1].markdown, pages[1].flags) == ("", ["failed"])


def test_gemini_first_with_the_real_pymupdf_backup(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", digital_page, scanned_page)
    good = f"# Refund policy\n\n{PARAGRAPH}"
    client = FakeClient(answer(f"=== PAGE 1 ===\n{good}\n=== PAGE 2 ===\nScanned text here."))

    document = extract_document(
        path,
        "pdf",
        strategy="rich_first",
        fast=PyMuPDFEngine(),
        rich=GeminiEngine(client=client),
        max_pages=500,
    )

    assert [call["pages"] for call in client.models.calls] == [2]  # every page, one call
    assert document.report()["pages_per_engine"] == {"gemini": 2}
    assert document.pages[0].markdown.startswith("# Refund policy")


def test_check_sends_the_other_text_and_marks_the_page_checked(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", digital_page)
    corrected = f"# Refund policy\n\n{PARAGRAPH}"
    client = FakeClient(answer(f"=== PAGE 1 ===\n{corrected}"))
    sent = []
    original = client.models.generate_content

    def spy(*, model, contents, config):
        sent.append(contents[1])
        return original(model=model, contents=contents, config=config)

    client.models.generate_content = spy

    page = GeminiEngine(client=client).check(path, 1, "Refund polcy. Our refund ...")

    assert "Refund polcy. Our refund ..." in sent[0]
    assert "The page is the truth" in sent[0]
    assert page.markdown == corrected
    assert page.flags == ["checked"]
    assert page.input_tokens == 1000


def test_a_failed_check_is_flagged_not_raised(tmp_path, no_sleep):
    path = make_pdf(tmp_path / "a.pdf", digital_page)
    bad = errors.ClientError(400, {"error": {"code": 400, "message": "bad"}})

    page = GeminiEngine(client=FakeClient(bad)).check(path, 1, "some text")

    assert (page.markdown, page.flags) == ("", ["failed"])


def test_a_blocked_answer_is_flagged_with_the_reason(tmp_path, caplog):
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page)
    client = FakeClient(answer("", finish="FinishReason.RECITATION"))

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert all("stopped_recitation" in p.flags for p in pages)
    assert "stopped with RECITATION" in caplog.text


def test_a_blocked_request_is_flagged_too(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    blocked = SimpleNamespace(
        text=None,
        usage_metadata=None,
        candidates=[],
        prompt_feedback=SimpleNamespace(block_reason="BlockedReason.SAFETY"),
    )

    pages = GeminiEngine(client=FakeClient(blocked)).extract(path, "pdf")

    assert "stopped_safety" in pages[0].flags


def test_one_page_without_the_marker_line_is_still_used(tmp_path, caplog):
    path = make_pdf(tmp_path / "a.pdf", scanned_page)
    client = FakeClient(answer("The refund is paid within fourteen days."))

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert pages[0].markdown == "The refund is paid within fourteen days."
    assert pages[0].flags == []


def test_several_pages_without_markers_are_reported(tmp_path, caplog):
    path = make_pdf(tmp_path / "a.pdf", scanned_page, scanned_page)
    client = FakeClient(answer("Some text without any page markers at all."))

    pages = GeminiEngine(client=client).extract(path, "pdf")

    assert all("missing" in p.flags for p in pages)
    assert "answer starts 'Some text without" in caplog.text


def test_hybrid_uses_the_text_layer_when_gemini_gives_nothing_usable(tmp_path):
    from tests.test_extraction import _scan_with_hidden_text

    path = make_pdf(tmp_path / "a.pdf", _scan_with_hidden_text)
    client = FakeClient(answer("", finish="RECITATION"))

    document = extract_document(
        path,
        "pdf",
        strategy="hybrid",
        fast=PyMuPDFEngine(),
        rich=GeminiEngine(client=client),
        max_pages=500,
    )

    page = document.pages[0]
    assert page.engine == "pymupdf"  # the hidden OCR text, better than nothing
    assert "stopped_recitation" in page.flags and "rich_failed" in page.flags
    assert page.reasons == ["scanned_text_layer"]


def test_the_prompt_asks_for_text_in_pictures_too():
    from ingestion.extraction.gemini_engine import CHECK_PROMPT, PROMPT

    for prompt in (PROMPT, CHECK_PROMPT):
        assert "Text in pictures counts too" in prompt
    assert "Write [no text] only if the page shows no words" in PROMPT


# ---------------------------------------------------------------- pictures (decision 0041)
class FakeImageModels:
    def __init__(self, reply):
        self.reply = reply
        self.calls: list[dict] = []

    def generate_content(self, *, model, contents, config):
        part = contents[0].inline_data
        self.calls.append({"mime": part.mime_type, "bytes": part.data, "prompt": contents[1]})
        return self.reply


DESCRIPTION = (
    "Picture: The lunch menu of a cafe.\n\nShows: A printed menu with prices.\n\n"
    "Search words: menu, food, prices, lunch\n\nText in the picture:\n| Dish | Price |\n"
    "| --- | --- |\n| Dosa | 120 |"
)


@pytest.mark.parametrize(("file_type", "mime"), [("png", "image/png"), ("jpeg", "image/jpeg")])
def test_a_picture_is_described_in_one_call(tmp_path, file_type, mime):
    path = tmp_path / f"menu.{file_type}"
    path.write_bytes(b"picture bytes")
    client = SimpleNamespace(models=FakeImageModels(answer(DESCRIPTION, tokens_in=300)))

    (page,) = GeminiEngine(client=client).extract(path, file_type)

    (call,) = client.models.calls
    assert (call["mime"], call["bytes"]) == (mime, b"picture bytes")
    assert "Search words:" in call["prompt"] and "Never guess who a person is" in call["prompt"]
    assert page.number is None and page.engine == "gemini" and not page.flags
    assert page.markdown == DESCRIPTION
    assert (page.input_tokens, page.output_tokens) == (300, 500)


def test_an_empty_picture_description_is_flagged(tmp_path):
    path = tmp_path / "x.webp"
    path.write_bytes(b"x")
    client = SimpleNamespace(models=FakeImageModels(answer("", finish="FinishReason.SAFETY")))

    (page,) = GeminiEngine(client=client).extract(path, "webp")

    assert "empty" in page.flags and "stopped_safety" in page.flags


def test_a_picture_through_the_router_is_one_page_less_text(tmp_path):
    from ingestion.extraction.router import first_pass

    path = tmp_path / "menu.png"
    path.write_bytes(b"x")
    gemini = GeminiEngine(client=SimpleNamespace(models=FakeImageModels(answer(DESCRIPTION))))

    result = first_pass(
        path, "png", strategy="hybrid", fast=PyMuPDFEngine(), max_pages=10, docx=gemini
    )

    assert result.rich_pages == []
    assert result.document.markdown.strip() == DESCRIPTION
