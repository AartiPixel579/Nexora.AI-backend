"""Privacy layers 1-3 for every Nexora.AI service (B17 - Aarti).

Layer 1  keep_only()           keep only the fields the tenant or form needs
Layer 2  find_personal_data()  find personal data (Presidio + our Indian checks)
Layer 3  protect()             find it AND replace / mask / remove it

Typical use, before a chat message is saved or sent to the AI model:

    from platform_common.privacy import protect

    safe = protect(message)
    save(safe.text)                      # "Call me on <PHONE_NUMBER_1>"
    safe.contains_personal_data          # True
    safe.personal_data_types             # ["PHONE_NUMBER"]
    safe.tokens                          # {"<PHONE_NUMBER_1>": "98765 43210"} -> vault (B27)

Layers 2 and 3 need the extra:  pip install "platform-common[privacy]"
(Presidio, spaCy and the en_core_web_lg model). Layer 1 works without it.
Decision: docs/decisions/0009-privacy-layers.md
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from platform_common.privacy.minimize import Minimized, keep_only

__all__ = [
    "Action",
    "Finding",
    "Minimized",
    "ProtectedText",
    "PERSONAL_DATA_TYPES",
    "find_personal_data",
    "keep_only",
    "protect",
    "warm_up",
]

_LAYERS_2_AND_3 = {
    "Action",
    "Finding",
    "ProtectedText",
    "PERSONAL_DATA_TYPES",
    "find_personal_data",
    "warm_up",
}


def _layers_2_and_3():
    """Layers 2 and 3 are imported only when used, so layer 1 works without Presidio."""
    try:
        from platform_common.privacy import anonymize, detect
    except ModuleNotFoundError as exc:
        raise ImportError(
            "Privacy layers 2-3 need the extra: pip install 'platform-common[privacy]' "
            f"(missing: {exc.name})."
        ) from exc
    return anonymize, detect


def __getattr__(name: str):
    if name in _LAYERS_2_AND_3:
        anonymize, detect = _layers_2_and_3()
        return getattr(anonymize, name, None) or getattr(detect, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def protect(
    text: str,
    *,
    actions: Mapping[str, str] | None = None,
    default_action: str = "token",
    types: list[str] | None = None,
    min_score: float | None = None,
    language: str | None = None,
    known_text: Iterable[str] | None = None,
    names: bool = True,
):
    """Layers 2 + 3: find the personal data in `text` and protect it.

    actions:  per type, "token" (default), "mask" or "remove",
              e.g. {"IN_AADHAAR": "mask", "CREDIT_CARD": "remove"}.
    language: the text's language (ISO code) if known. None or "en": the English name
              model. "de", "fr", "es", "hi", "pt": names only after phrases like "mein Name
              ist". Any other language: no names (the name model knows only English).
    known_text: the company's own texts used for this answer (privacy layer 6): a name
              that also appears in them is the company's ("Procyra"), not hidden.
              Numbers, emails, IDs and cards are always protected.
    names:    False = do not look for person names at all (the chatbot's own answers,
              0009 update 2026-12-29: the model never sees a visitor's name, so a "name"
              there is a false alarm). Numbers, emails, IDs and cards are still protected.
    """
    anonymize, detect = _layers_2_and_3()
    if not names:
        types = [t for t in (types or detect.PERSONAL_DATA_TYPES) if t != "PERSON"]
    Action = anonymize.Action
    findings = detect.find_personal_data(
        text,
        types=types,
        min_score=detect.DEFAULT_MIN_SCORE if min_score is None else min_score,
        language=language,
        known_text=known_text,
    )
    return anonymize.anonymize(
        text,
        findings,
        actions={name: Action(action) for name, action in (actions or {}).items()},
        default_action=Action(default_action),
    )
