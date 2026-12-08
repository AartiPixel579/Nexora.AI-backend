"""The privacy layers for knowledge candidates (B17).

A learned answer is shown to EVERY future end user, so it must never carry one person's
data. Two things count as personal data here:

1. anything the privacy scan finds in the text (a phone number, an Aadhaar number, ...);
2. placeholders the privacy layers already put in, like <PHONE_NUMBER_1>: the ticket
   history is saved after protect(), so an agent's reply "Call 98765 43210" arrives here
   as "Call <PHONE_NUMBER_1>". Such an answer only made sense for that one person.

Texts are always saved after protect(), so a real value is never stored - even when a
knowledge editor types one in. The candidate then shows contains_personal_data = true
and cannot be approved until the text is fixed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from platform_common.privacy import PERSONAL_DATA_TYPES, protect

# A placeholder made by protect(): <TYPE_1>, <TYPE_2>, ... for the known types only
_PLACEHOLDER = re.compile(r"<(" + "|".join(PERSONAL_DATA_TYPES) + r")_\d+>")


@dataclass(frozen=True)
class CheckedText:
    question: str
    answer: str
    personal_data_types: list[str]

    @property
    def contains_personal_data(self) -> bool:
        return bool(self.personal_data_types)


def _check(text: str) -> tuple[str, set[str]]:
    """The protected text, and the types of personal data found or already masked in it."""
    if not text:
        return text, set()
    safe = protect(text)
    return safe.text, set(safe.personal_data_types) | set(_PLACEHOLDER.findall(safe.text))


def safe_note(note: str | None) -> str | None:
    """A reviewer's note, with personal data replaced by placeholders (empty -> None)."""
    if not note or not note.strip():
        return None
    return protect(note.strip()).text


def check(question: str, answer: str) -> CheckedText:
    """Protect both texts and report which kinds of personal data they contain."""
    safe_question, question_types = _check(question)
    safe_answer, answer_types = _check(answer)
    return CheckedText(
        question=safe_question,
        answer=safe_answer,
        personal_data_types=sorted(question_types | answer_types),
    )
