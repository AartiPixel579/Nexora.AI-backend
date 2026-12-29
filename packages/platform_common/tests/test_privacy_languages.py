"""Privacy in German, French, Spanish and Hindi text (decision 0009, language=...).

The name model knows only English and took ordinary German words for names ("Wie heißt
du?" -> "<PERSON_1> du?"). With the text's language, names in de/fr/es/hi are found only
after a cue phrase; every other type is found exactly as before. Real Presidio and spaCy.
"""

import pytest

from platform_common.privacy import find_personal_data, protect
from platform_common.privacy.names import find_names
from tests.test_privacy_detect import MUST_FIND, MUST_NOT_FIND


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("de", "Wie heißt du?"),
        ("de", "Hallo! Wie kann ich Ihnen helfen?"),
        ("de", "Hallo! Haben Sie Fragen zu unseren AI Studios und Agenten?"),
        ("de", "Dazu liegen mir keine Informationen vor. Bei Fragen oder Wünschen können Sie "
               "sich gerne an unser Team wenden!"),  # fmt: skip
        ("de", "Erzähl mir etwas über Selbstständige in Amerika in den letzten zehn Jahren."),
        ("de", "Ich bin müde und habe eine Frage."),
        ("fr", "Comment ça va ?"),
        ("fr", "Je suis content, merci beaucoup !"),
        ("es", "¿Cómo estás?"),
        ("es", "Soy de Madrid y quiero saber el precio."),
        ("hi", "main theek hoon"),
        ("hi", "आप कैसे हैं?"),
    ],
)
def test_ordinary_sentences_are_unchanged(language, text):
    result = protect(text, language=language)

    assert result.text == text
    assert result.tokens == {}


@pytest.mark.parametrize(
    ("language", "text", "expected"),
    [
        ("de", "Mein Name ist Hans Müller", "Mein Name ist <PERSON_1>"),
        ("de", "Hallo, ich heiße Anna und brauche Hilfe.", "Hallo, ich heiße <PERSON_1> und "
               "brauche Hilfe."),  # fmt: skip
        ("de", "mein name ist: hans", "mein name ist: <PERSON_1>"),
        ("de", "Ich bin Jonas Weber, Kunde seit 2020.", "Ich bin <PERSON_1>, Kunde seit 2020."),
        ("fr", "Bonjour, je m'appelle Marie Dupont.", "Bonjour, je m'appelle <PERSON_1>."),
        ("fr", "Mon nom est Luc", "Mon nom est <PERSON_1>"),
        ("fr", "Je suis Claire et j'ai une question", "Je suis <PERSON_1> et j'ai une question"),
        ("es", "Hola, me llamo juan pérez", "Hola, me llamo <PERSON_1>"),
        ("es", "Mi nombre es Lucía García y vivo en Lima", "Mi nombre es <PERSON_1> y vivo en "
               "Lima"),  # fmt: skip
        ("es", "Soy Carlos", "Soy <PERSON_1>"),
        ("hi", "mera naam Rahul Sharma hai", "mera naam <PERSON_1> hai"),
        ("hi", "मेरा नाम राहुल है", "मेरा नाम <PERSON_1> है"),
        ("hi", "namaste, main Priya hoon", "namaste, main <PERSON_1> hoon"),
    ],
)
def test_names_after_a_cue_phrase_are_masked(language, text, expected):
    result = protect(text, language=language)

    assert result.text == expected
    assert result.personal_data_types == ["PERSON"]


@pytest.mark.parametrize(
    ("text", "value", "data_type"),
    [
        ("Meine E-Mail ist ravi.kumar@example.com", "ravi.kumar@example.com", "EMAIL_ADDRESS"),
        ("Ruf mich an: +91 98765 43210", "+91 98765 43210", "PHONE_NUMBER"),
        ("Meine Aadhaar ist 4991 1866 5246", "4991 1866 5246", "IN_AADHAAR"),
        ("Meine Karte: 4111 1111 1111 1111", "4111 1111 1111 1111", "CREDIT_CARD"),
        ("IBAN DE89370400440532013000 bitte", "DE89370400440532013000", "IBAN_CODE"),
        ("PAN: ABCPK1234F, danke", "ABCPK1234F", "IN_PAN"),
    ],
)
@pytest.mark.parametrize("language", ["de", "fr", "es", "hi"])
def test_numbers_emails_and_ids_are_masked_in_every_language(text, value, data_type, language):
    result = protect(text, language=language)

    assert value not in result.text
    assert f"<{data_type}_1>" in result.text


def test_a_phone_after_a_cue_is_a_phone_not_a_name():
    result = protect("Mein Name ist Hans, Telefon 9876543210", language="de")

    assert result.text == "Mein Name ist <PERSON_1>, Telefon <PHONE_NUMBER_1>"


@pytest.mark.parametrize("language", [None, "en"])
@pytest.mark.parametrize(("data_type", "text", "value"), MUST_FIND)
def test_english_finds_exactly_as_before(language, data_type, text, value):
    assert find_personal_data(text, language=language) == find_personal_data(text)


@pytest.mark.parametrize("language", ["it", "nl", "xx"])
@pytest.mark.parametrize(("data_type", "text", "value"), MUST_FIND)
def test_other_languages_find_everything_but_names(language, data_type, text, value):
    """A language without cue phrases: no name check (0009 update 2026-12-29)."""
    expected = [f for f in find_personal_data(text) if f.type != "PERSON"]
    assert find_personal_data(text, language=language) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Estamos pausando as operações do hello. Cadastre-se no site para ser o primeiro.",
        "Siamo aperti dal lunedì al venerdì. Iscriviti alla newsletter.",
    ],
)
def test_portuguese_and_italian_words_are_not_names(text):
    assert protect(text, language="pt").text == text
    assert protect(text, language="it").text == text


def test_numbers_are_still_found_in_a_language_without_cues():
    result = protect("Chiama +91 98765 43210 o scrivi a ana@example.com", language="it")
    assert result.text == "Chiama <PHONE_NUMBER_1> o scrivi a <EMAIL_ADDRESS_1>"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Meu nome é João Silva e preciso de ajuda", "Meu nome é <PERSON_1> e preciso de ajuda"),
        ("Olá, me chamo Maria de Souza", "Olá, me chamo <PERSON_1>"),
        ("Sou Ana, cliente", "Sou <PERSON_1>, cliente"),
        ("sou cliente desde 2020", "sou cliente desde 2020"),
    ],
)
def test_portuguese_names_after_a_cue_are_masked(text, expected):
    """Portuguese added from the phrase table alone: how a new language is added."""
    assert protect(text, language="pt").text == expected


def test_names_false_skips_names_but_keeps_numbers():
    """The chatbot's own answers (layer 6): no names, everything else still protected."""
    text = "John Smith can help: call +91 98765 43210 or mail help@example.com"
    result = protect(text, names=False)
    assert "John Smith" in result.text
    assert "<PHONE_NUMBER_1>" in result.text and "<EMAIL_ADDRESS_1>" in result.text
    assert "<PERSON_1>" in protect(text).text


def test_names_false_keeps_a_chosen_type_list():
    result = protect("John at help@example.com", types=["PERSON", "EMAIL_ADDRESS"], names=False)
    assert result.text == "John at <EMAIL_ADDRESS_1>"


def test_cue_languages_come_from_the_phrase_table():
    from platform_common.privacy import names

    assert set(names.CUE_LANGUAGES) == {"de", "fr", "es", "hi", "pt"}
    assert set(names.CUE_LANGUAGES) == set(names.WEAK_CUES)


@pytest.mark.parametrize("text", MUST_NOT_FIND)
def test_english_messages_without_personal_data_stay_unchanged(text):
    assert protect(text, language="en").text == text


def test_the_full_english_support_message_is_unchanged_with_en():
    text = "Hi, I am Ravi Kumar. Call me on +91 98765 43210."
    assert protect(text, language="en").text == protect(text).text


def test_the_gap_a_name_without_a_cue_is_not_found():
    # written down in decision 0009: per-language models later
    assert protect("Hier ist Hans, ich habe eine Frage", language="de").text == (
        "Hier ist Hans, ich habe eine Frage"
    )


def test_only_name_words_are_taken():
    text = "Mein Name ist Hans Peter Müller Schmidt"
    spans = find_names(text, "de")
    assert [text[s.start : s.end] for s in spans] == ["Hans Peter Müller"]  # at most 3 words
    assert find_names("Sasoy Carlos", "es") == []  # "soy" inside another word
    assert find_names("Mein Name ist Hans", "en") == []  # only de / fr / es / hi
