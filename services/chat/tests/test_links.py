"""Links in answers (decision 0025): only addresses that are in the knowledge."""

import pytest

from conversations import answer as answers

PASSAGES = [
    ("Procyra runs procure to pay. [Open Studio](https://procyra.example.com/open).",
     "https://www.example.com/studios/procyra"),
    ("Download our [price list](https://www.example.com/files/prices.pdf).", None),
    ("Page 3 of the brochure.", "https://www.example.com/files/Brochure.pdf#page=3"),
]  # fmt: skip
KNOWN = answers.known_links(PASSAGES)


def test_known_links_are_the_passages_addresses_and_the_links_in_their_text():
    assert KNOWN == {
        "https://www.example.com/studios/procyra",
        "https://procyra.example.com/open",
        "https://www.example.com/files/prices.pdf",
        "https://www.example.com/files/Brochure.pdf#page=3",
    }


def test_each_passage_shows_its_address_to_the_model():
    _system, content = answers.build_prompt(
        "Link to Procyra?", PASSAGES, company="Acme", bot="Bot", language="en"
    )

    assert "[Passage 1]\nAddress: https://www.example.com/studios/procyra\nProcyra" in content
    assert "[Passage 2]\nDownload" in content  # no address: none shown
    assert "Address: javascript" not in content


def test_the_rules_ask_for_links_only_when_wanted():
    system, _ = answers.build_prompt("x", PASSAGES, company="Acme", bot="Bot", language="en")
    assert "give a web address only when the customer asks for a link" in system
    assert "never invent, shorten or change one" in system


@pytest.mark.parametrize(
    "answer",
    [
        "Open it here: [Open Studio](https://procyra.example.com/open).",
        "Here is the page: https://www.example.com/studios/procyra.",
        "The price list: https://www.example.com/files/prices.pdf",
        "See https://www.example.com/files/Brochure.pdf#page=3, page 3.",
        "No link in this answer.",
    ],
)
def test_links_from_the_knowledge_stay(answer):
    assert answers.only_known_links(answer, KNOWN) == (answer, 0)


@pytest.mark.parametrize(
    ("answer", "cleaned"),
    [
        (
            "Open it here: [Open Studio](https://procyra.example.com/login).",
            "Open it here: Open Studio.",
        ),
        ("Visit https://evil.example.net/phish now.", "Visit now."),
        ("Here: https://www.example.com/studios/procyr.", "Here: ."),  # changed by one letter
        (
            "Open [here](https://procyra.example.com/open?ref=<PERSON_1>).",  # privacy layer
            "Open here.",
        ),
    ],
)
def test_links_not_in_the_knowledge_are_removed(answer, cleaned):
    text, removed = answers.only_known_links(answer, KNOWN)

    assert removed == 1
    assert text == cleaned
