"""Word error rate (WER) of an extracted text against a hand-written reference (B15 - Kiran).

WER = (words to replace + insert + delete to turn the output into the reference)
      / words in the reference.  0.0 = perfect, 0.1 = one word in ten is wrong.

Before comparing, both texts are normalised the same way: page markers and Markdown signs
removed, lowercase, punctuation removed. Devanagari vowel signs (matras) are kept, so Hindi
words stay whole.

A reference may cover only some pages: write `<!-- page N -->` before each page in the
reference file, and only those pages of the output are compared.
"""

from __future__ import annotations

import re
import unicodedata

PAGE_MARKER = re.compile(r"<!--\s*page\s+(\d+)\s*-->")
MAX_WORDS = 20_000  # longer texts would make the comparison very slow


def normalise(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", PAGE_MARKER.sub(" ", text)).lower()
    kept = []
    for char in text:
        category = unicodedata.category(char)
        # punctuation (P*) and symbols (S*, e.g. | # *) become spaces; letters, digits and
        # combining marks (M*, e.g. Hindi matras) stay
        kept.append(" " if category[0] in {"P", "S"} else char)
    return "".join(kept).split()


def split_pages(text: str) -> dict[int, str]:
    """{page number: text} of a Markdown text with page markers ({} if it has none)."""
    parts = PAGE_MARKER.split(text)
    return {int(parts[i]): parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def word_error_rate(output: str, reference: str) -> float:
    """WER of `output` against `reference`; only the reference's pages if it has markers."""
    reference_pages = split_pages(reference)
    if reference_pages:
        output_pages = split_pages(output)
        output = "\n".join(output_pages.get(number, "") for number in sorted(reference_pages))
        reference = "\n".join(reference_pages[number] for number in sorted(reference_pages))

    expected, got = normalise(reference), normalise(output)
    if not expected:
        raise ValueError("The reference text is empty.")
    if len(expected) > MAX_WORDS or len(got) > MAX_WORDS:
        raise ValueError(
            f"Texts over {MAX_WORDS} words are too slow to compare; use a reference with "
            "page markers for a few pages instead."
        )
    return _edit_distance(got, expected) / len(expected)


def _edit_distance(got: list[str], expected: list[str]) -> int:
    """Fewest word insertions, deletions and replacements (Levenshtein), two rows at a time."""
    previous = list(range(len(expected) + 1))
    for i, word in enumerate(got, start=1):
        current = [i] + [0] * len(expected)
        for j, target in enumerate(expected, start=1):
            current[j] = min(
                previous[j] + 1,  # extra word in the output
                current[j - 1] + 1,  # missing word
                previous[j - 1] + (word != target),  # same or replaced
            )
        previous = current
    return previous[-1]
