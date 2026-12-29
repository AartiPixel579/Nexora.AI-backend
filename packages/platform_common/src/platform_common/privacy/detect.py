"""Privacy layer 2: find personal data in a text (B17 - Aarti).

Microsoft Presidio with the spaCy model en_core_web_lg, set up for our needs:
- only the types in PERSONAL_DATA_TYPES (no US-only checks, no dates, places or URLs:
  "Do you deliver to Pune on Monday?" must reach the chatbot unchanged);
- our Indian checks (recognizers.py) and Presidio's Aadhaar check (Verhoeff checksum);
- spaCy only for person names, with its typical mistakes removed (see _clean);
- the name model knows only English, so it is used only on English text (language None
  or "en"). For a language with cue phrases (names.CUE_LANGUAGES: de, fr, es, hi, pt) names
  are found only after phrases like "mein Name ist" (names.py); for any other language
  ("it", "nl", ...) no names are found. Every other type is found the same way in every
  language.

Loading spaCy takes a few seconds, so the engine is built once per process and reused.
Call warm_up() when a service starts, so the first user does not wait.

Results never contain the found text itself, only its type and position, so they are
safe to log.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass

from presidio_analyzer import AnalyzerEngine, RecognizerRegistry, RecognizerResult
from presidio_analyzer.nlp_engine import NerModelConfiguration, SpacyNlpEngine
from presidio_analyzer.predefined_recognizers import (
    CreditCardRecognizer,
    IbanRecognizer,
    InAadhaarRecognizer,
    IpRecognizer,
    SpacyRecognizer,
)

from platform_common.privacy import names
from platform_common.privacy.recognizers import LANGUAGE, our_recognizers

SPACY_MODEL = "en_core_web_lg"
DEFAULT_MIN_SCORE = 0.6

PERSONAL_DATA_TYPES = (
    "PERSON",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CREDIT_CARD",
    "IBAN_CODE",
    "IP_ADDRESS",
    "IN_AADHAAR",
    "IN_PAN",
    "IN_BANK_ACCOUNT",
    "IN_IFSC",
    "IN_UPI_ID",
)

# When two findings overlap, the more specific one wins (a validated number beats a
# name spaCy guessed; a number right after "account" is a bank account even if it also
# passes the card checksum); within the same rank, the higher score wins.
_RANK = {"PERSON": 0, "IP_ADDRESS": 1, "PHONE_NUMBER": 2, "IN_UPI_ID": 3, "IN_BANK_ACCOUNT": 9}
_DEFAULT_RANK = 5

# Words spaCy sometimes mistakes for (part of) a name: "My Aadhaar", "PAN ABCPK1234F"
_NOT_A_NAME = re.compile(
    r"(?i)\b(aadhaar|aadhar|pan|upi|ifsc|account|a/c|card|phone|mobile|email|otp|pin)\b"
)


@dataclass(frozen=True)
class Finding:
    """One piece of personal data: its type, where it is, how sure we are.
    Deliberately without the text itself."""

    type: str
    start: int
    end: int
    score: float


_engine: AnalyzerEngine | None = None
_engine_lock = threading.Lock()


def _build_engine() -> AnalyzerEngine:
    ner = NerModelConfiguration(
        # spaCy is only trusted for names; everything else comes from the checks
        model_to_presidio_entity_mapping={"PERSON": "PERSON", "PER": "PERSON"},
        labels_to_ignore=["ORG", "GPE", "LOC", "NORP", "FAC", "DATE", "TIME", "MONEY"],
    )
    nlp_engine = SpacyNlpEngine(
        models=[{"lang_code": LANGUAGE, "model_name": SPACY_MODEL}],
        ner_model_configuration=ner,
    )
    nlp_engine.load()

    registry = RecognizerRegistry(supported_languages=[LANGUAGE])
    for recognizer in [
        SpacyRecognizer(supported_language=LANGUAGE, supported_entities=["PERSON"]),
        CreditCardRecognizer(supported_language=LANGUAGE),  # with the Luhn checksum
        IbanRecognizer(supported_language=LANGUAGE),  # with the IBAN checksum
        IpRecognizer(supported_language=LANGUAGE),
        InAadhaarRecognizer(supported_language=LANGUAGE),  # with the Verhoeff checksum
        *our_recognizers(),
    ]:
        registry.add_recognizer(recognizer)

    return AnalyzerEngine(registry=registry, nlp_engine=nlp_engine, supported_languages=[LANGUAGE])


def get_engine() -> AnalyzerEngine:
    """The shared engine (built on first use, then reused)."""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                _engine = _build_engine()
    return _engine


def warm_up() -> None:
    """Load the spaCy model now (e.g. when the service starts)."""
    find_personal_data("warm up")


def find_personal_data(
    text: str,
    *,
    types: tuple[str, ...] | list[str] | None = None,
    min_score: float = DEFAULT_MIN_SCORE,
    language: str | None = None,
    known_text: Iterable[str] | None = None,
) -> list[Finding]:
    """All personal data in the text, sorted by position, without overlaps.

    language: the text's language (ISO code: "en", "de", "pt", ...). None or "en": the
    English name model. A language in names.CUE_LANGUAGES: names only after a cue phrase.
    Any other language: no names (the English model would take ordinary words for names,
    "Cadastre-se" -> <PERSON_1>). All other types are found the same way in every language.
    known_text: texts that are not a visitor's data (the company's knowledge used for an
    answer, 0009 update 2026-12-22). A NAME found in the text that also appears in them, as
    whole words, is not personal data here ("Procyra", "Pixelvyne.ai"). Only names: numbers,
    emails, IDs and cards are always found.
    """
    if not text or not text.strip():
        return []
    wanted = list(types) if types is not None else list(PERSONAL_DATA_TYPES)
    unknown = set(wanted) - set(PERSONAL_DATA_TYPES)
    if unknown:
        raise ValueError(f"Unknown personal data types: {sorted(unknown)}")

    english = language in (None, "en")
    by_cue = language in names.CUE_LANGUAGES and "PERSON" in wanted
    entities = wanted if english else [t for t in wanted if t != "PERSON"]
    results = []
    if entities:
        results = get_engine().analyze(
            text=text, language=LANGUAGE, entities=entities, score_threshold=min_score
        )
    if by_cue and names.SCORE >= min_score:
        results += [
            RecognizerResult("PERSON", span.start, span.end, names.SCORE)
            for span in names.find_names(text, language)
        ]
    if known_text:
        results = _without_known_names(text, results, known_text)
    return _clean(text, results)


def _without_known_names(text: str, results, known_text: Iterable[str]) -> list:
    known = " ".join(" ".join(part.split()) for part in known_text if part).casefold()
    if not known:
        return list(results)
    kept = []
    for result in results:
        if result.entity_type == "PERSON":
            name = " ".join(text[result.start : result.end].split()).casefold()
            pattern = rf"(?<![^\W_]){re.escape(name)}(?![^\W_])"
            if name and re.search(pattern, known):
                continue  # the company's own words, not the visitor's
        kept.append(result)
    return kept


def _clean(text: str, results: list[RecognizerResult]) -> list[Finding]:
    """Remove spaCy's typical mistakes and keep one finding per piece of text."""
    candidates = [
        result
        for result in results
        if not (result.entity_type == "PERSON" and _looks_wrong_for_a_name(text, result))
    ]
    # Strongest first; a finding is kept only if it does not overlap one already kept
    candidates.sort(
        key=lambda r: (_RANK.get(r.entity_type, _DEFAULT_RANK), r.score, r.end - r.start),
        reverse=True,
    )
    kept: list[RecognizerResult] = []
    for result in candidates:
        if all(result.end <= other.start or result.start >= other.end for other in kept):
            kept.append(result)
    kept.sort(key=lambda r: r.start)
    return [Finding(r.entity_type, r.start, r.end, round(r.score, 2)) for r in kept]


def _looks_wrong_for_a_name(text: str, result: RecognizerResult) -> bool:
    found = text[result.start : result.end]
    return any(character.isdigit() for character in found) or bool(_NOT_A_NAME.search(found))
