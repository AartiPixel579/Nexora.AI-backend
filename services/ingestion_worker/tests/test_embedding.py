"""Gemini embeddings and the 0017 benchmark with a fake Gemini client (no key, no network)."""

from __future__ import annotations

import hashlib
import json
import math
from types import SimpleNamespace

import pytest
from google.genai import errors

from ingestion.embedding import benchmark, gemini_embedder
from ingestion.embedding.benchmark import (
    Chunk,
    comparable,
    is_right,
    read_questions,
    split_into_chunks,
)
from ingestion.embedding.gemini_embedder import (
    DOCUMENT,
    QUERY,
    EmbeddingError,
    GeminiEmbedder,
    normalise,
)


def word_vector(text: str, size: int) -> list[float]:
    """A fake embedding: words hashed into `size` slots (similar words -> similar vectors),
    deliberately not of length 1."""
    vector = [0.0] * size
    for word in comparable(text).split():
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % size] += 3.0
    vector[0] += 0.5  # never all zeros
    return vector


class FakeModels:
    def __init__(self, failures=()):
        self.failures = list(failures)
        self.calls: list[dict] = []

    def embed_content(self, *, model, contents, config):
        self.calls.append(
            {"model": model, "contents": list(contents), "task": config.task_type,
             "size": config.output_dimensionality}
        )  # fmt: skip
        if self.failures:
            raise self.failures.pop(0)
        size = config.output_dimensionality
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=word_vector(t, size)) for t in contents]
        )


def fake_client(failures=()):
    return SimpleNamespace(models=FakeModels(failures))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(gemini_embedder.time, "sleep", slept.append)
    return slept


# ------------------------------------------------------------------------ embedder
def test_embeds_in_batches_with_size_and_task_type():
    client = fake_client()
    embedder = GeminiEmbedder(dimensions=8, batch_size=2, client=client)
    vectors = embedder.embed(["refund", "warranty", "invoice"], DOCUMENT)

    assert len(vectors) == 3 and all(len(v) == 8 for v in vectors)
    assert [len(c["contents"]) for c in client.models.calls] == [2, 1]
    assert {(c["task"], c["size"], c["model"]) for c in client.models.calls} == {
        (DOCUMENT, 8, "gemini-embedding-001")
    }
    assert embedder.label == "gemini-embedding-001@8"
    assert embedder.stats.calls == 2 and embedder.stats.texts == 3


def test_vectors_are_normalised():
    vector = GeminiEmbedder(dimensions=16, client=fake_client()).embed(["refund days"], QUERY)[0]
    assert math.isclose(sum(x * x for x in vector), 1.0, rel_tol=1e-9)
    with pytest.raises(EmbeddingError):
        normalise([0.0, 0.0])


def test_busy_answers_are_retried_with_the_pause_gemini_asks_for(no_sleep):
    busy = errors.ClientError(
        429,
        {"error": {"code": 429, "message": "slow down", "details": [
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "12s"}]}},
    )  # fmt: skip
    unavailable = errors.ServerError(503, {"error": {"code": 503, "message": "busy"}})
    client = fake_client([busy, unavailable])
    vectors = GeminiEmbedder(dimensions=4, client=client).embed(["refund"], DOCUMENT)

    assert len(vectors) == 1
    assert len(client.models.calls) == 3
    assert no_sleep == [13.0, 10]


def test_network_errors_are_retried(no_sleep):
    client = fake_client([TimeoutError("read timed out")])
    assert GeminiEmbedder(dimensions=4, client=client).embed(["refund"], DOCUMENT)
    assert no_sleep == [5]


def test_other_errors_fail_at_once():
    bad = errors.ClientError(400, {"error": {"code": 400, "message": "bad"}})
    client = fake_client([bad])
    with pytest.raises(EmbeddingError):
        GeminiEmbedder(dimensions=4, client=client).embed(["refund"], DOCUMENT)
    assert len(client.models.calls) == 1


def test_gives_up_after_the_last_retry():
    unavailable = errors.ServerError(503, {"error": {"code": 503, "message": "busy"}})
    client = fake_client([unavailable] * 3)
    with pytest.raises(EmbeddingError):
        GeminiEmbedder(dimensions=4, max_retries=2, client=client).embed(["refund"], DOCUMENT)
    assert len(client.models.calls) == 3


def test_a_wrong_vector_size_is_an_error():
    class WrongSize(FakeModels):
        def embed_content(self, *, model, contents, config):
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0, 0.0])])

    client = SimpleNamespace(models=WrongSize())
    with pytest.raises(EmbeddingError):
        GeminiEmbedder(dimensions=4, client=client).embed(["refund"], DOCUMENT)


def test_missing_key_fails_loudly(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_USE_VERTEX", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        GeminiEmbedder(dimensions=4).embed(["refund"], DOCUMENT)


# ------------------------------------------------------------------------- chunking
def test_the_benchmark_uses_the_b16_chunker():
    markdown = (
        "<!-- page 1 -->\n\n# Refunds\n\n"
        + "Refunds are paid within fourteen days. " * 12
        + "\n\n<!-- page 2 -->\n\n## Returns\n\n"
        + "Returns need the receipt. " * 12
    )
    chunks = split_into_chunks("a.pdf", markdown, max_tokens=120)

    assert [c.page for c in chunks] == [1, 2]
    assert chunks[0].text.startswith("Refunds\n\n# Refunds")  # the section path is embedded
    assert chunks[1].text.startswith("Refunds › Returns\n\n## Returns")
    assert [c.index for c in chunks] == [0, 1]
    assert chunks[-1].name == "a.pdf p2 #1"


def test_a_text_without_page_markers_has_no_page():
    chunks = split_into_chunks("a.docx", "Paragraph one is about refunds.", max_tokens=500)
    assert [(c.page, c.text) for c in chunks] == [(None, "Paragraph one is about refunds.")]


def test_empty_pages_give_no_chunks():
    assert split_into_chunks("a.pdf", "<!-- page 1 -->\n\n<!-- page 2 -->\n", 500) == []


# ------------------------------------------------------------------- right answers
def test_answers_ignore_markdown_punctuation_and_case():
    chunk = Chunk("t.pdf", 2, 0, "| Plan | Price |\n|---|---|\n| **Gold** | 290 INR |")
    assert is_right(chunk, {"answer": "gold 290 INR", "file": ""})
    assert not is_right(chunk, {"answer": "Gold 29", "file": ""})  # whole words only
    assert not is_right(chunk, {"answer": "Gold 290 INR", "file": "other.pdf"})
    assert is_right(chunk, {"answer": "Silver 100 INR || Gold 290 INR", "file": ""})


def test_hindi_answers_keep_their_vowel_signs():
    chunk = Chunk("h.pdf", 1, 0, "सामान वापस मिलने के बाद चौदह दिनों के भीतर पैसा लौटाया जाता है।")
    assert is_right(chunk, {"answer": "चौदह दिनों के भीतर", "file": ""})
    assert not is_right(chunk, {"answer": "चौदह दिन", "file": ""})
    assert comparable("चौदह") == "चौदह"


def test_questions_need_a_question_and_an_answer(tmp_path):
    path = tmp_path / "q.csv"
    path.write_text("id,language,question,answer,file\n,en,How long?,fourteen days,\n", "utf-8")
    assert read_questions(path)[0]["id"] == "q1"
    path.write_text("id,language,question,answer,file\nq1,en,How long?,,\n", "utf-8")
    with pytest.raises(ValueError, match="line 2"):
        read_questions(path)


# ------------------------------------------------------------------------ benchmark
def make_folder(tmp_path, questions: str):
    texts = tmp_path / "results" / "hybrid-gemini"
    texts.mkdir(parents=True)
    # Two sections, each long enough to be its own chunk (B16's chunker joins tiny sections)
    refunds = "Refunds are paid within fourteen days after we receive the item. " * 6
    warranty = "The warranty covers manufacturing defects but not accidental damage. " * 6
    (texts / "policy.pdf.md").write_text(
        f"<!-- page 1 -->\n\n# Refunds\n\n{refunds}\n\n"
        f"<!-- page 2 -->\n\n# Warranty\n\n{warranty}\n",
        "utf-8",
    )
    (texts / "hindi.pdf.md").write_text(
        "<!-- page 1 -->\n\nपासवर्ड बदलने का लिंक तीस मिनट तक मान्य रहता है।\n", "utf-8"
    )
    docx = tmp_path / "results" / "rich-docling"
    docx.mkdir()
    (docx / "guide.docx.md").write_text("Invoices are sent by email every month.\n", "utf-8")
    (docx / "policy.pdf.md").write_text("Docling text: must not be used.\n", "utf-8")
    (tmp_path / "embedding-questions.csv").write_text(
        "id,language,question,answer,file\n" + questions, "utf-8"
    )
    return tmp_path


QUESTIONS = (
    "q1,en,When are refunds paid after we receive the item?,within fourteen days,policy.pdf\n"
    "q2,en,Does the warranty cover accidental damage?,not accidental damage,\n"
    "q3,hi,पासवर्ड बदलने का लिंक कितने मिनट तक मान्य है?,तीस मिनट,\n"
    "q4,en,How are invoices sent?,sent by email,guide.docx\n"
    "q5,en,Is there a loyalty programme?,loyalty points,\n"
)


def test_benchmark_runs_every_size_and_writes_a_summary(tmp_path, capsys):
    folder = make_folder(tmp_path, QUESTIONS)
    client = fake_client()

    assert benchmark.main([str(folder), "--dimensions", "64,32"], client=client) == 0

    summary = (folder / "results" / "embedding" / "summary.md").read_text("utf-8")
    assert "4 chunks from 3 files" in summary  # policy.pdf from hybrid-gemini, not Docling
    assert "| 64 | 4 | all | 100% | 100% | 1.00 |" in summary
    assert "| 32 | 1 | hi |" in summary
    assert 'q5: answer "loyalty points"' in summary  # in no chunk: left out
    assert "Not first at 64" in summary
    sizes = {c["size"] for c in client.models.calls}
    tasks = {c["task"] for c in client.models.calls}
    assert sizes == {64, 32} and tasks == {DOCUMENT, QUERY}
    assert (folder / "results" / "embedding" / "gemini-embedding-001@64.jsonl").exists()
    assert "Saved:" in capsys.readouterr().out


def test_a_second_run_reuses_the_saved_vectors(tmp_path):
    folder = make_folder(tmp_path, QUESTIONS)
    benchmark.main([str(folder), "--dimensions", "64"], client=fake_client())

    client = fake_client()
    benchmark.main([str(folder), "--dimensions", "64"], client=client)

    assert client.models.calls == []
    summary = (folder / "results" / "embedding" / "summary.md").read_text("utf-8")
    assert "| cached |" in summary


def test_new_questions_embed_only_the_new_texts(tmp_path):
    folder = make_folder(tmp_path, QUESTIONS)
    benchmark.main([str(folder), "--dimensions", "64"], client=fake_client())
    with (folder / "embedding-questions.csv").open("a", encoding="utf-8") as file:
        file.write("q6,en,What does the warranty cover?,manufacturing defects,\n")

    client = fake_client()
    benchmark.main([str(folder), "--dimensions", "64"], client=client)

    assert [c["contents"] for c in client.models.calls] == [["What does the warranty cover?"]]
    store = folder / "results" / "embedding" / "gemini-embedding-001@64.jsonl"
    assert all(len(json.loads(line)["vector"]) == 64 for line in store.read_text().splitlines())


def test_misses_are_listed_with_the_first_result(tmp_path):
    # The answer is on page 2 but the question words match page 1 only
    folder = make_folder(
        tmp_path, "q1,en,refunds paid fourteen days receive item,accidental damage,\n"
    )
    benchmark.main([str(folder), "--dimensions", "64"], client=fake_client())
    summary = (folder / "results" / "embedding" / "summary.md").read_text("utf-8")
    assert "- q1 (en) refunds paid fourteen days receive item -> rank " in summary
    assert "first result policy.pdf p1 #0" in summary


def test_unknown_question_files_are_reported(tmp_path):
    folder = make_folder(tmp_path, "q1,en,Refunds?,fourteen days,missing.pdf\n")
    with pytest.raises(SystemExit):
        benchmark.main([str(folder)], client=fake_client())


def test_no_texts_is_reported(tmp_path):
    (tmp_path / "embedding-questions.csv").write_text("id,language,question,answer,file\n")
    with pytest.raises(SystemExit):
        benchmark.main([str(tmp_path)], client=fake_client())
