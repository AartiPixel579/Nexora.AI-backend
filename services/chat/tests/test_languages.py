"""Replies follow the language each message is written in (languages.py)."""

import pytest

from conversations import languages


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Hallo, wie geht es dir?", "de"),
        ("Was kostet das?", "de"),
        ("Danke schön!", "de"),
        ("Hello, how are you?", "en"),
        ("What is an AI Studio?", "en"),
        ("Do you sell cars?", "en"),
        ("¿Hola, cómo estás?", "es"),
        ("¿Cuánto cuesta el plan?", "es"),
        ("Bonjour, ça va ?", "fr"),
        ("Combien coûte le service ?", "fr"),
        ("नमस्ते", "hi"),
        ("आपकी कीमत क्या है?", "hi"),
        ("aap kaise ho", "hi"),
        ("mujhe price batao", "hi"),
    ],
)
def test_the_language_of_a_message(message, expected):
    assert languages.detect(message) == expected


@pytest.mark.parametrize("message", ["ok", "123", "", "   ", "😊", "AI Studio", "<PERSON_1>"])
def test_unclear_messages_have_no_language(message):
    assert languages.detect(message) is None


def test_unclear_means_the_conversations_language():
    assert languages.reply_language("ok", "fr") == "fr"
    assert languages.reply_language("Hallo, wie geht es dir?", "en") == "de"


def test_no_word_is_listed_for_two_languages():
    seen = {}
    for language, words in languages.WORDS.items():
        for word in words:
            assert word not in seen, f"{word!r}: {seen.get(word)} and {language}"
            seen[word] = language
