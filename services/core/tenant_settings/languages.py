"""The languages the chatbot speaks (decision 0030).

Only these five: the chat service understands exactly these (greetings, small talk, the
"I don't know" answers, language detection). A company picks one or more of them and one of
them as the default. Anything else is refused when saved.

Versions saved before 0030 may hold other codes ("ta", "en-IN"). Like the crawl limits
(0025), they are fixed whenever settings are read or copied; history is never rewritten:
"en-IN" becomes "en", unsupported codes are dropped, and if nothing is left the chatbot
speaks English. A default that was dropped becomes the first language left.
"""

from __future__ import annotations

SUPPORTED_LANGUAGES = {
    "en": "English",
    "hi": "Hindi",
    "de": "German",
    "es": "Spanish",
    "fr": "French",
}
FALLBACK_LANGUAGE = "en"


def base(code: object) -> str:
    """'EN-in' -> 'en' (the part before the region)."""
    return str(code or "").strip().split("-")[0].lower()


def supported_only(languages: object, default_language: object) -> tuple[list[str], str]:
    """Saved languages and default inside today's list (see the module text)."""
    kept: list[str] = []
    for code in languages if isinstance(languages, list) else []:
        language = base(code)
        if language in SUPPORTED_LANGUAGES and language not in kept:
            kept.append(language)
    if not kept:
        kept = [FALLBACK_LANGUAGE]
    default = base(default_language)
    return kept, default if default in kept else kept[0]
