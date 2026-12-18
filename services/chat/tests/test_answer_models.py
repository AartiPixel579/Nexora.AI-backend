"""Backup answer models: when one Gemini model fails, the next one answers (B21)."""

from types import SimpleNamespace

import pytest

from config.settings import DEFAULT_ANSWER_MODELS, answer_models
from conversations import answer as answers


class FakeModels:
    """Stands in for client.models: each model name answers or raises as told."""

    def __init__(self, outcomes):
        self.outcomes = outcomes  # model -> text, or an exception to raise
        self.asked = []

    def generate_content(self, *, model, contents, config):
        self.asked.append(model)
        outcome = self.outcomes[model]
        if isinstance(outcome, Exception):
            raise outcome
        usage = SimpleNamespace(prompt_token_count=120, candidates_token_count=15)
        return SimpleNamespace(text=outcome, usage_metadata=usage)


class Busy(Exception):
    """Like google.genai.errors.ServerError: carries the HTTP status in .code."""

    code = 503


def answerer(outcomes, models=("first", "second", "third")):
    writer = answers.GeminiAnswerer(models=list(models))
    fake = FakeModels(outcomes)
    writer._client = SimpleNamespace(models=fake)
    return writer, fake


def test_the_first_model_answers_when_it_works():
    writer, fake = answerer({"first": "Open 9 to 6.", "second": "x", "third": "x"})

    reply = writer("rules", "question")

    assert reply.text == "Open 9 to 6."
    assert reply.model == "first"
    assert (reply.input_tokens, reply.output_tokens) == (120, 15)
    assert fake.asked == ["first"]


def test_a_busy_model_hands_over_to_the_next_one(caplog):
    writer, fake = answerer({"first": Busy("overloaded"), "second": "Open 9 to 6.", "third": "x"})

    reply = writer("rules", "question")

    assert reply.text == "Open 9 to 6."
    assert reply.model == "second"  # usage events record the model that really answered
    assert fake.asked == ["first", "second"]
    assert "answer model first failed: Busy (503)" in caplog.text
    assert "answered with backup model second" in caplog.text


@pytest.mark.parametrize(
    "problem",
    [Busy("overloaded"), TimeoutError("slow"), ValueError("model not found"), ""],
    ids=["busy", "too-slow", "refused", "empty-answer"],
)
def test_every_kind_of_failure_moves_on_to_the_next_model(problem):
    writer, fake = answerer({"first": problem, "second": Busy("also busy"), "third": "Yes."})

    assert writer("rules", "question").model == "third"
    assert fake.asked == ["first", "second", "third"]


def test_only_when_every_model_fails_is_the_answer_unavailable():
    writer, fake = answerer({"first": Busy("a"), "second": Busy("b"), "third": Busy("c")})

    with pytest.raises(answers.AnswerUnavailable):
        writer("rules", "question")
    assert fake.asked == ["first", "second", "third"]  # each model once, no endless retrying


def test_no_further_model_is_tried_once_the_total_time_is_used(settings, monkeypatch, caplog):
    settings.ANSWER_TOTAL_SECONDS = 45
    clock = iter([0.0, 30.0, 50.0])  # start, before model 2, before model 3
    monkeypatch.setattr(answers.time, "monotonic", lambda: next(clock))
    writer, fake = answerer({"first": Busy("a"), "second": Busy("b"), "third": "too late"})

    with pytest.raises(answers.AnswerUnavailable):
        writer("rules", "question")
    assert fake.asked == ["first", "second"]
    assert "out of time after 2" in caplog.text


def test_texts_are_never_logged(caplog):
    writer, _ = answerer({"first": Busy("a"), "second": "The secret answer", "third": "x"})

    writer("rules", "my private question")

    assert "my private question" not in caplog.text
    assert "The secret answer" not in caplog.text


def test_by_default_it_uses_the_models_from_the_settings(settings):
    settings.GEMINI_ANSWER_MODELS = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-3.5-flash"]

    writer = answers.GeminiAnswerer()

    assert writer.models == ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-3.5-flash"]
    assert writer.model == "gemini-3.8-flash"


# --------------------------------------------------------------------- settings


def test_default_models_are_five_different_ones():
    assert answer_models("", "") == list(DEFAULT_ANSWER_MODELS)
    assert len(set(DEFAULT_ANSWER_MODELS)) == 5
    assert DEFAULT_ANSWER_MODELS[0] == "gemini-3.5-flash-lite"


def test_gemini_answer_model_only_changes_the_first_choice():
    assert answer_models("", "gemini-3.5-flash")[:2] == [
        "gemini-3.5-flash",
        "gemini-3.5-flash-lite",
    ]
    assert len(answer_models("", "gemini-3.5-flash")) == 5  # no repeat of 3.5


def test_no_model_is_tried_twice():
    assert answer_models("a,b,a", "") == ["a", "b"]
