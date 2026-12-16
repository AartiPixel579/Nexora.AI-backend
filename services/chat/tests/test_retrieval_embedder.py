"""Question embeddings (B20): the same model, size and task type as the chunks (0017)."""

import math
from types import SimpleNamespace

import pytest
from google.genai import errors

from retrieval import embedder as embedder_module
from retrieval.embedder import DIMENSIONS, LABEL, EmbeddingUnavailable, GeminiEmbedder


class FakeModels:
    def __init__(self, answers):
        self.answers = list(answers)  # vectors, or exceptions to raise
        self.calls = []

    def embed_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(embeddings=[SimpleNamespace(values=v) for v in answer])


def fake_client(*answers):
    return SimpleNamespace(models=FakeModels(answers))


def busy(code=503):
    return errors.APIError(code, {"error": {"code": code, "message": "busy", "status": "X"}})


@pytest.fixture(autouse=True)
def no_sleeping(monkeypatch):
    monkeypatch.setattr(embedder_module.time, "sleep", lambda seconds: None)


def test_the_question_is_embedded_like_the_chunks():
    client = fake_client([[3.0, 4.0] + [0.0] * (DIMENSIONS - 2)])

    vector = GeminiEmbedder(client=client).embed_question("Returns?")

    call = client.models.calls[0]
    assert call["model"] == "gemini-embedding-001"
    assert call["contents"] == ["Returns?"]
    assert call["config"].task_type == "RETRIEVAL_QUERY"
    assert call["config"].output_dimensionality == 768
    assert LABEL == "gemini-embedding-001@768"  # the label the worker stores with chunks
    assert vector[:2] == pytest.approx([0.6, 0.8])  # normalised to length 1
    assert math.isclose(sum(x * x for x in vector), 1.0)


def test_a_busy_service_is_tried_once_more():
    client = fake_client(busy(), [[1.0] * DIMENSIONS])

    vector = GeminiEmbedder(client=client).embed_question("Returns?")

    assert len(client.models.calls) == 2
    assert len(vector) == DIMENSIONS


@pytest.mark.parametrize("problem", [busy(503), busy(400), TimeoutError()])
def test_the_chat_does_not_wait_forever(problem):
    client = fake_client(problem, problem)

    with pytest.raises(EmbeddingUnavailable):
        GeminiEmbedder(client=client).embed_question("Returns?")

    assert len(client.models.calls) <= 2


def test_a_wrong_size_answer_is_refused():
    client = fake_client([[1.0] * 1536])

    with pytest.raises(EmbeddingUnavailable):
        GeminiEmbedder(client=client).embed_question("Returns?")


def test_a_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_USE_VERTEX", raising=False)

    with pytest.raises(EmbeddingUnavailable, match="GEMINI_API_KEY"):
        GeminiEmbedder().embed_question("Returns?")
