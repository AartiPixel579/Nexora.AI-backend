"""B15 evaluation: word error rate and the comparison script (fast setups only, no Docling)."""

from __future__ import annotations

import csv
import json

import pytest

from ingestion.extraction import evaluate
from ingestion.extraction.quality import normalise, split_pages, word_error_rate
from tests.documents import PARAGRAPH, digital_page, make_docx, make_pdf, table_page


# ---------------------------------------------------------------- word error rate
def test_normalise_drops_markdown_punctuation_and_page_markers():
    text = "<!-- page 3 -->\n# Refund | Policy: **14** days!"

    assert normalise(text) == ["refund", "policy", "14", "days"]


def test_hindi_words_keep_their_vowel_signs():
    assert normalise("नमस्ते दुनिया, यह परीक्षण है।") == ["नमस्ते", "दुनिया", "यह", "परीक्षण", "है"]


@pytest.mark.parametrize(
    "output, reference, expected",
    [
        ("the cat sat", "the cat sat", 0.0),
        ("the cat", "the cat sat", 1 / 3),  # one word missing
        ("the dog sat", "the cat sat", 1 / 3),  # one word wrong
        ("the big cat sat", "the cat sat", 1 / 3),  # one word too many
        ("", "the cat sat", 1.0),
    ],
)
def test_word_error_rate(output, reference, expected):
    assert word_error_rate(output, reference) == pytest.approx(expected)


def test_reference_with_page_markers_compares_only_those_pages():
    output = "<!-- page 1 -->\nwrong words here\n\n<!-- page 2 -->\nthe cat sat"
    reference = "<!-- page 2 -->\nthe cat sat"

    assert word_error_rate(output, reference) == 0.0


def test_split_pages():
    assert split_pages("<!-- page 1 -->\na\n<!-- page 4 -->\nb") == {1: "\na\n", 4: "\nb"}
    assert split_pages("no markers") == {}


def test_empty_reference_is_an_error():
    with pytest.raises(ValueError):
        word_error_rate("text", "   ")


# ---------------------------------------------------------------- the script
@pytest.fixture
def folder(tmp_path):
    make_pdf(tmp_path / "policy.pdf", digital_page, digital_page)
    make_pdf(tmp_path / "prices.pdf", digital_page, table_page)
    make_docx(tmp_path / "faq.docx")
    (tmp_path / "policy.pdf.reference.md").write_text(
        f"<!-- page 2 -->\nRefund policy\n\n{PARAGRAPH}", encoding="utf-8"
    )
    (tmp_path / "documents.csv").write_text(
        "file,type,language,source_url\n"
        "policy.pdf,digital,en,https://example.com/policy.pdf\n"
        "prices.pdf,tables,hi,https://example.com/prices.pdf\n"
        "faq.docx,docx,en,https://example.com/faq.docx\n",
        encoding="utf-8",
    )
    return tmp_path


def run(folder, *args):
    return evaluate.main([str(folder), "--setups", "fast-pymupdf,fast-pypdfium2", *args])


def results(folder) -> list[dict]:
    with (folder / "results" / "results.csv").open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def test_every_pdf_goes_through_every_setup(folder):
    assert run(folder) == 0

    rows = results(folder)
    assert {(r["file"], r["setup"]) for r in rows} == {
        ("policy.pdf", "fast-pymupdf"),
        ("policy.pdf", "fast-pypdfium2"),
        ("prices.pdf", "fast-pymupdf"),
        ("prices.pdf", "fast-pypdfium2"),
    }  # DOCX is only measured under rich-docling
    policy = next(r for r in rows if r["file"] == "policy.pdf" and r["setup"] == "fast-pymupdf")
    assert policy["status"] == "ok" and policy["pages"] == "2"
    assert float(policy["wer"]) == 0.0
    assert (folder / "results" / "fast-pymupdf" / "policy.pdf.md").exists()


def test_summary_and_score_sheet(folder):
    run(folder)

    summary = (folder / "results" / "summary.md").read_text(encoding="utf-8")
    assert "| fast-pymupdf | 2 | 0 |" in summary
    assert "Mean WER (hi)" in summary
    with (folder / "scores.csv").open(encoding="utf-8", newline="") as file:
        sheet = list(csv.DictReader(file))
    assert {r["file"] for r in sheet} == {"prices.pdf"}  # only tables/columns/scanned


def test_score_sheet_is_never_overwritten(folder):
    (folder / "scores.csv").write_text("my scores\n", encoding="utf-8")

    run(folder)

    assert (folder / "scores.csv").read_text(encoding="utf-8") == "my scores\n"


def test_documents_over_the_production_limits_are_skipped(folder, monkeypatch):
    monkeypatch.setenv("EXTRACTION_MAX_FILE_BYTES", "100")

    run(folder)

    assert {r["status"] for r in results(folder)} == {"skipped"}
    assert "larger than" in results(folder)[0]["error"]


def test_limit_and_unknown_setup(folder):
    run(folder, "--limit", "1")
    assert {r["file"] for r in results(folder)} == {"policy.pdf"}

    with pytest.raises(SystemExit):
        evaluate.main([str(folder), "--setups", "best-one"])


def test_only_runs_the_named_files(folder):
    run(folder, "--only", "prices.pdf, faq.docx")
    assert {r["file"] for r in results(folder)} == {"prices.pdf"}  # DOCX: rich-docling only

    with pytest.raises(SystemExit):
        run(folder, "--only", "missing.pdf")


def test_without_documents_csv_every_file_is_used(folder):
    (folder / "documents.csv").unlink()

    run(folder)

    assert {r["file"] for r in results(folder)} == {"policy.pdf", "prices.pdf"}


def test_a_second_run_continues_instead_of_starting_again(folder, monkeypatch):
    run(folder, "--limit", "1")
    calls = []
    real = evaluate.extract_document
    monkeypatch.setattr(
        evaluate, "extract_document", lambda *a, **k: calls.append(a[0]) or real(*a, **k)
    )

    run(folder, "--limit", "1")  # same document: nothing to do again

    assert {r["file"] for r in results(folder)} == {"policy.pdf"}
    rows = (folder / "results" / "fast-pymupdf.jsonl").read_text().splitlines()
    assert len(rows) == 1


def test_fresh_starts_again(folder):
    run(folder)
    run(folder, "--fresh")

    rows = (folder / "results" / "fast-pymupdf.jsonl").read_text().splitlines()
    assert len(rows) == 2  # policy.pdf and prices.pdf, once each


def test_summary_combines_setups_from_separate_runs(folder):
    evaluate.main([str(folder), "--setups", "fast-pymupdf"])
    evaluate.main([str(folder), "--setups", "fast-pypdfium2"])

    summary = (folder / "results" / "summary.md").read_text(encoding="utf-8")
    assert "| fast-pymupdf |" in summary and "| fast-pypdfium2 |" in summary


def test_a_line_cut_off_by_a_crash_is_ignored(folder):
    run(folder)
    log = folder / "results" / "fast-pymupdf.jsonl"
    log.write_text(log.read_text() + '{"file": "prices.pd', encoding="utf-8")

    run(folder)

    assert len(results(folder)) == 4


def test_gemini_setups_are_only_run_when_named(folder):
    named = [s for s, (_, _, rich) in evaluate.SETUPS.items() if rich == "gemini"]
    assert named == ["rich-gemini", "hybrid-gemini", "gemini-first"]

    evaluate.main([str(folder), "--only", "policy.pdf"])  # the default setups

    assert not any(r["setup"] in named for r in results(folder))


def test_summary_shows_gemini_tokens_cost_and_pages_to_check():
    rows = [
        {"file": "scan.pdf", "type": "scanned", "language": "en", "setup": "hybrid-gemini",
         "status": "ok", "pages": 4, "seconds": 8, "seconds_per_page": 2, "wer": "0.05",
         "ai_pages": 2, "input_tokens": 1200, "output_tokens": 1600, "flagged_pages": 1,
         "waited_seconds": 42.4, "flags": '{"3": ["text_layer_differs"]}'},
    ]  # fmt: skip

    summary = evaluate.summarise(rows, {})

    assert "## AI engine (Gemini)" in summary
    # 1200 * 0.25/1M + 1600 * 1.50/1M = $0.0027 for 2 Gemini pages, 4 pages uploaded
    assert "| hybrid-gemini | 2 | 600 | 800 | $1.35 | $0.68 | 1 | 42s |" in summary
    assert 'scan.pdf (hybrid-gemini): {"3": ["text_layer_differs"]}' in summary


def test_documents_that_failed_on_a_busy_service_run_again(folder, monkeypatch):
    out = folder / "results"
    out.mkdir()
    log = out / "fast-pymupdf.jsonl"
    busy = {
        "file": "policy.pdf",
        "setup": "fast-pymupdf",
        "status": "error",
        "error": "The document reading service is not available.",
        "temporary": True,
    }
    log.write_text(json.dumps(busy) + "\n", encoding="utf-8")

    run(folder, "--setups", "fast-pymupdf", "--only", "policy.pdf")

    rows = [r for r in results(folder) if r["file"] == "policy.pdf"]
    assert [r["status"] for r in rows] == ["ok"]  # only the latest result counts


def test_compare_shows_expected_and_extracted_text_side_by_side(tmp_path):
    from ingestion.extraction import compare

    folder = tmp_path
    (folder / "documents.csv").write_text(
        "file,type,language,source_url\nscan.pdf,scanned,en,\nreal.pdf,scanned,en,\n",
        encoding="utf-8",
    )
    (folder / "scan.pdf").write_bytes(b"%PDF")
    (folder / "real.pdf").write_bytes(b"%PDF")
    (folder / "scan.reference.md").write_text("Refunds are paid within 14 days.", "utf-8")
    out = folder / "results"
    (out / "gemini-first").mkdir(parents=True)
    (out / "rich-docling").mkdir()
    (out / "gemini-first" / "scan.pdf.md").write_text("Refunds are paid within 14 days.", "utf-8")
    (out / "gemini-first" / "real.pdf.md").write_text("Policy text", "utf-8")
    (out / "rich-docling" / "scan.pdf.md").write_text("Refunds ar paid", "utf-8")
    ok = {"status": "ok", "pages_per_engine": '{"gemini": 1}'}
    (out / "gemini-first.jsonl").write_text(
        json.dumps({"file": "scan.pdf", **ok}) + "\n" + json.dumps({"file": "real.pdf", **ok}),
        encoding="utf-8",
    )
    (out / "rich-docling.jsonl").write_text(
        json.dumps({"file": "scan.pdf", "status": "ok", "pages_per_engine": '{"docling": 1}'})
        + "\n"
        + json.dumps({"file": "real.pdf", "status": "error", "error": "No text"}),
        encoding="utf-8",
    )

    assert compare.main([str(folder), "--type", "scanned"]) == 0

    page = (out / "compare-scanned.html").read_text(encoding="utf-8")
    assert "0% errors" in page and "gemini 1p" in page
    assert "failed" in page and "No text" in page
    assert "No expected text for this document" in page  # real.pdf has no reference
    assert "Expected" in page and "Extracted (rich-docling)" in page
