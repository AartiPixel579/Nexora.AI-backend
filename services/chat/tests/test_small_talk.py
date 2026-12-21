"""Recognising whole-message small talk in the five languages (small_talk.py)."""

import pytest

from conversations import small_talk


@pytest.mark.parametrize(
    "message, kind",
    [
        ("hello", "greeting"),
        ("Hello!!! 😊", "greeting"),
        ("  Good   morning. ", "greeting"),
        ("hey there", "greeting"),
        ("Namaste ji", "greeting"),
        ("नमस्ते", "greeting"),
        ("¡Hola!", "greeting"),
        ("Bonjour", "greeting"),
        ("Guten Morgen", "greeting"),
        ("how are you?", "how_are_you"),
        ("Hi, how are you?", "how_are_you"),
        ("what's up", "how_are_you"),
        ("आप कैसे हैं?", "how_are_you"),
        ("Comment ça va ?", "how_are_you"),
        ("thank you", "thanks"),
        ("ok thanks", "thanks"),
        ("Danke schön", "thanks"),
        ("धन्यवाद", "thanks"),
        ("bye", "goodbye"),
        ("thanks, bye", "thanks"),
        ("Auf Wiedersehen", "goodbye"),
        ("who are you?", "who_are_you"),
        ("Hello, who are you?", "who_are_you"),
        ("आप कौन हैं", "who_are_you"),
    ],
)
def test_small_talk_is_recognised(message, kind):
    assert small_talk.classify(message) == kind


@pytest.mark.parametrize(
    "message",
    [
        "Hi, what are your prices?",
        "hello I need help with my order 1234",
        "thanks but the refund did not arrive",
        "How are your loans calculated?",
        "Who are your partners?",
        "",
        "   ",
        "hello " * 10,
    ],
)
def test_questions_are_not_small_talk(message):
    assert small_talk.classify(message) is None


def test_replies_use_the_names_and_fall_back_without_them():
    assert small_talk.reply("greeting", "en", bot="Asha", company="Acme") == (
        "Hello! I'm Asha, Acme's assistant. How can I help you today?"
    )
    assert small_talk.reply("greeting", "de", bot="", company="") == "Hallo! Wie kann ich helfen?"
    assert small_talk.reply("thanks", "pt", bot="Asha", company="Acme").startswith("You're")
