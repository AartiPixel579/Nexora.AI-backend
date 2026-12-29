"""Person names in non-English text, found only after a cue phrase (decision 0009).

Our name model (spaCy en_core_web_lg) knows only English. On German, French, Spanish or
Hindi text it takes ordinary words for names ("Wie heißt du?" -> "<PERSON_1> du?"), so for
those languages it is not used (nor for any language other than English). Instead a name
counts only right after a phrase people use to give their name:
"Mein Name ist Hans Müller" -> "Mein Name ist <PERSON_1>".

The gap: a name typed without such a phrase ("Hier ist Hans, ...") is not found in these
languages. Emails, phones, IDs and cards are found as before, in every language.

Two kinds of cue:
- STRONG ("mein Name ist", "je m'appelle", "me llamo", "mera naam", "मेरा नाम"): the next
  1-3 words are the name, in any case ("me llamo juan perez").
- WEAK ("ich bin", "je suis", "soy"): also used for "I am happy", so only words that start
  with a capital letter count ("Ich bin Hans" yes, "ich bin müde" no). In German this also
  hides capitalised nouns ("Ich bin Kunde"): hiding too much is the safe side.
- Hindi "main ... hoon" ("main Rahul hoon"): the 1-3 words in between.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

STRONG_CUES = {
    "de": ("mein name ist", "ich heiße", "ich heisse"),
    "fr": ("je m'appelle", "je m’appelle", "mon nom est"),
    "es": ("me llamo", "mi nombre es"),
    "hi": ("mera naam", "mera nam", "मेरा नाम"),
    "pt": ("meu nome é", "meu nome e", "me chamo", "chamo-me", "eu me chamo"),
}
WEAK_CUES = {
    "de": ("ich bin",),
    "fr": ("je suis",),
    "es": ("soy",),
    "hi": (),
    "pt": ("sou",),
}

# Words that end a name ("Mein Name ist Hans und ...", "mera naam Rahul hai"). Not "de":
# it is inside names ("Maria de Souza")
STOP_WORDS = {
    "und", "aus", "ich", "et", "je", "y", "yo", "and", "from", "aur", "e", "eu", "hai", "hain",
    "hoon",
    "hun", "hu", "main", "है", "हूँ", "हूं", "और",
}  # fmt: skip

# "main theek hoon" (I am fine) is not a name
# The languages with cue phrases. To add a language: add its phrases to STRONG_CUES and
# WEAK_CUES (and its "and"/"from" words to STOP_WORDS) plus tests; nothing else changes.
# Any other language except English gets no name check at all (numbers, emails, IDs and
# cards are still found), since the English name model is wrong on it (0009 update).
CUE_LANGUAGES = tuple(STRONG_CUES)

HINDI_NOT_NAMES = {
    "theek", "thik", "accha", "acha", "achha", "khush", "bhi", "ready", "fine", "ok",
    "yahan", "wahan", "ghar", "busy", "free", "student", "customer",
}  # fmt: skip

MAX_NAME_WORDS = 3
SCORE = 0.85  # above the 0.6 minimum; below the number checks, which win overlaps anyway

# A word: letters (any script), Devanagari signs, inside apostrophes or hyphens
_WORD = r"(?:[^\W\d_]|[\u0900-\u097f])+(?:['’-](?:[^\W\d_]|[\u0900-\u097f])+)*"
_WORD_RE = re.compile(_WORD)
_GAP = re.compile(r"[ \t]*[:,]?[ \t]*")  # "mein Name ist: Hans"
_HINDI_MAIN_HOON = re.compile(
    rf"(?i)(?<![^\W_])(?:main|mai|mein)\s+((?:{_WORD})(?:\s+{_WORD}){{0,2}})\s+(?:hoon|hun|hu)\b"
)


@dataclass(frozen=True)
class NameSpan:
    start: int
    end: int


def find_names(text: str, language: str) -> list[NameSpan]:
    """Where the names are, for a language in CUE_LANGUAGES (else none)."""
    if language not in CUE_LANGUAGES or not text:
        return []
    spans = []
    lowered = text.lower()  # not casefold(): "ß" must keep its length
    for cue in STRONG_CUES[language]:
        spans += _after_cue(text, lowered, cue, capital_only=False)
    for cue in WEAK_CUES[language]:
        spans += _after_cue(text, lowered, cue, capital_only=True)
    if language == "hi":
        for match in _HINDI_MAIN_HOON.finditer(text):
            words = [w for w in _WORD_RE.finditer(match.group(1))]
            said = [w.group().lower() for w in words]
            if words and not any(w in STOP_WORDS or w in HINDI_NOT_NAMES for w in said):
                start = match.start(1)
                spans.append(NameSpan(start + words[0].start(), start + words[-1].end()))
    return spans


def _after_cue(text: str, lowered: str, cue: str, *, capital_only: bool) -> list[NameSpan]:
    spans = []
    start = 0
    while (found := lowered.find(cue, start)) != -1:
        start = found + len(cue)
        # the cue must be whole words: not "soy" inside "Sasoy"
        if found > 0 and _is_letter(lowered[found - 1]):
            continue
        if start < len(text) and _is_letter(text[start]):
            continue
        position = _GAP.match(text, start).end()
        if position == start:
            continue  # no space or ":" after the cue
        span = _name_words(text, position, capital_only=capital_only)
        if span is not None:
            spans.append(span)
    return spans


def _is_letter(char: str) -> bool:
    return char.isalnum() or "\u0900" <= char <= "\u097f"


def _name_words(text: str, position: int, *, capital_only: bool) -> NameSpan | None:
    """The 1-3 words from `position` that make up the name, or None."""
    first = last = None
    for _ in range(MAX_NAME_WORDS):
        match = _WORD_RE.match(text, position)
        if match is None:
            break
        word = match.group()
        if word.lower() in STOP_WORDS or (capital_only and not word[0].isupper()):
            break
        first = match.start() if first is None else first
        last = match.end()
        # only plain spaces continue a name; a comma or full stop ends it
        gap = re.match(r"[ \t]+", text[last:])
        if gap is None:
            break
        position = last + gap.end()
    if first is None:
        return None
    return NameSpan(first, last)
