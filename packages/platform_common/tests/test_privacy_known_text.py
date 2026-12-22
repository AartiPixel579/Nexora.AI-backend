"""Privacy layer 6 and the company's own words (decision 0009, update 2026-12-22).

The English name model takes unknown product and company names for people ("Studio by
Pixelvyne.ai" -> "Studio by <PERSON_1>"). In an answer, a name that also appears in the
knowledge passages used for it is the company's content, not a visitor's data, so it stays.
Real Presidio and spaCy.
"""

import pytest

from platform_common.privacy import find_personal_data, protect

KNOWLEDGE = [
    "Zephire Talent Studio is an AI recruiting Studio by Pixelvyne.ai.",
    "Procyra runs procure to pay. Contact: sales@pixelvyne.ai, +91 98765 43210.",
    "Our founder Rahul Sharma started the company in 2021.",
]


@pytest.mark.parametrize(
    "answer",
    [
        "Zephire Talent Studio is an AI recruiting Studio by Pixelvyne.ai.",
        "You can find Procyra at https://www.procyra.ai/.",
        "The company was started by Rahul Sharma.",
        "The company was started by rahul sharma.",  # case does not matter
    ],
)
def test_names_from_the_knowledge_stay_in_the_answer(answer):
    assert protect(answer, known_text=KNOWLEDGE).text == answer


def test_without_the_knowledge_it_works_as_before():
    answer = "You can find Procyra at https://www.procyra.ai/."
    assert protect(answer).text == protect(answer, known_text=None).text
    assert protect(answer, known_text=[]).text == protect(answer).text


def test_a_name_that_is_not_in_the_knowledge_is_still_hidden():
    result = protect("Hi Ravi Kumar, Procyra can help you.", known_text=KNOWLEDGE, language="en")

    assert "Ravi" not in result.text
    assert "Procyra can help you." in result.text


def test_only_whole_words_count():
    # "Ravi" must not be kept because "Ravikumar Industries" is in the knowledge
    found = find_personal_data(
        "Please call Ravi tomorrow.", known_text=["Ravikumar Industries makes pumps."]
    )
    assert [f.type for f in found] == ["PERSON"]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Write to sales@pixelvyne.ai", "sales@pixelvyne.ai"),
        ("Call +91 98765 43210", "+91 98765 43210"),
    ],
)
def test_numbers_and_emails_are_always_protected_even_when_known(text, value):
    # Only names are kept: contact data stays protected as before
    assert value not in protect(text, known_text=KNOWLEDGE).text


def test_it_works_with_the_language_option_too():
    answer = "Mein Name ist Hans. Procyra hilft bei Rechnungen."
    result = protect(answer, language="de", known_text=["Procyra hilft bei Rechnungen."])

    assert result.text == "Mein Name ist <PERSON_1>. Procyra hilft bei Rechnungen."
