"""Which language did the visitor write in? ("en", "es", "pt", ... ISO 639-1 codes)

The chatbot replies in the language of each message, not the conversation's start language:
"Hallo, wie geht es dir?" in a conversation started in English gets a German reply. This
language goes to the AI model ("answer in Spanish") and picks our own replies (small talk,
"I don't have information about that"), and the privacy layers use it (decision 0009).

How (decision 0030 update 2026-12-29), offline, no AI call, a few milliseconds:
1. Devanagari letters mean Hindi.
2. The lingua library (statistical models of many languages) decides when it is sure:
   "Háblame del sitio web Hello." is Spanish, though "hello" is an English word. Which
   languages it knows is the setting CHAT_DETECT_LANGUAGES: a new language is added
   there, without code.
3. Otherwise (short messages, "ok", "merci", Hindi typed in Latin letters "aap kaise ho"):
   short lists of common words; only a clear winner counts. Otherwise None, and the
   conversation's language is used.
"""

from __future__ import annotations

from functools import lru_cache

from django.conf import settings
from lingua import IsoCode639_1, Language, LanguageDetectorBuilder

from conversations.small_talk import normalise

# Common words that are typical for ONE language (after normalise(): lower case, no accents,
# "fur" for "für", "ca" for "ça"). Words shared by two languages ("la", "que", "tu", "es",
# "de", "a", "du") are left out on purpose: they would not tell the languages apart, and
# neither are words that are also common names or terms ("ai" as in "AI Studio").
WORDS = {
    "en": {
        "the", "is", "are", "what", "whats", "how", "you", "your", "do", "does", "can", "i",
        "my", "me", "and", "of", "to", "hello", "hi", "hey", "thanks", "thank", "please",
        "who", "where", "when", "why", "about", "this", "that", "have", "has", "good",
        "morning", "evening", "bye", "goodbye", "an", "it", "for", "with", "there", "much",
        "price", "prices", "tell", "which", "will", "would", "need", "want", "help",
    },
    "de": {
        "der", "die", "das", "ist", "sind", "wie", "was", "wer", "wo", "warum", "ich",
        "und", "nicht", "ein", "eine", "einen", "mit", "fur", "hallo", "danke", "bitte",
        "geht", "dir", "gibt", "haben", "kann", "konnen", "mein", "meine", "guten", "morgen",
        "tag", "abend", "tschuss", "wiedersehen", "bist", "ihr", "ihnen", "auch", "wann",
        "welche", "kostet", "preis", "uber", "sie", "mir", "mich", "gut", "schon", "vielen",
    },
    "es": {
        "el", "los", "las", "son", "como", "cual", "quien", "donde", "por", "para", "y",
        "hola", "gracias", "buenos", "buenas", "dias", "tardes", "noches", "estas", "esta",
        "eres", "tengo", "puedo", "mi", "una", "uno", "con", "adios", "hasta", "luego",
        "sobre", "cuanto", "cuesta", "precio", "quiero", "necesito", "ayuda", "muchas",
        "usted", "ustedes", "tiene", "tienen", "hay", "porque", "cuando", "muy",
    },
    "fr": {
        "le", "les", "est", "sont", "quoi", "comment", "qui", "ou", "pourquoi", "je", "vous",
        "et", "un", "une", "des", "avec", "pour", "bonjour", "salut", "merci",
        "bonsoir", "ca", "va", "suis", "avez", "mon", "au", "revoir", "sur", "pas",
        "cest", "quel", "quelle", "combien", "coute", "prix", "veux", "besoin", "aide",
        "beaucoup", "vos", "votre", "nous", "quand", "tres", "il", "elle",
    },
    "hi": {  # Hindi in Latin letters (Devanagari is recognised by its letters)
        "kya", "hai", "hain", "aap", "aapka", "aapki", "aapke", "kaise", "kaisa", "kaisi",
        "ho", "mujhe", "mera", "meri", "nahi", "nahin", "kaun", "kahan", "kyun", "kyon",
        "namaste", "namaskar", "dhanyavad", "dhanyawad", "shukriya", "ji", "batao",
        "bataiye", "hum", "tum", "kab", "ka", "ki", "ke", "se", "kitna", "kitne", "chahiye",
        "milega", "karna", "karo", "kijiye", "theek", "accha", "acha", "bhai", "alvida",
    },
}  # fmt: skip


# lingua counts only when it is this sure, and this far ahead of the next language. Short
# messages ("Hello", "merci") are below this: the word lists decide them.
MIN_CONFIDENCE = 0.5
MIN_LEAD = 0.2


def detect(message: str) -> str | None:
    """'Hallo, wie geht es dir?' -> 'de'; 'नमस्ते' -> 'hi'; 'Olá, tudo bem?' -> 'pt';
    'ok' -> None (not clear)."""
    if any("\u0900" <= char <= "\u097f" for char in message):
        return "hi"
    listed = _by_word_lists(message)
    if listed == "hi":  # Hindi in Latin letters: the statistical models know only Devanagari
        return listed
    return _by_statistics(message) or listed


def language_name(code: str | None, default: str = "English") -> str:
    """'pt' -> 'Portuguese' (for the AI model's instructions)."""
    language = _language(code) if code else None
    return language.name.title() if language else default


def _by_statistics(message: str) -> str | None:
    if not message.strip():
        return None
    values = _detector().compute_language_confidence_values(message)
    if not values:
        return None
    best = values[0]
    second = values[1].value if len(values) > 1 else 0.0
    if best.value < MIN_CONFIDENCE or best.value - second < MIN_LEAD:
        return None
    return best.language.iso_code_639_1.name.lower()


def _language(code: str) -> Language | None:
    iso = getattr(IsoCode639_1, code.strip().upper(), None)
    return Language.from_iso_code_639_1(iso) if iso is not None else None


@lru_cache(maxsize=1)
def _detector():
    """Built once per process, on the first message (well under a second; about 50 MB).
    Unknown codes in the setting are skipped."""
    known = [lang for lang in map(_language, settings.CHAT_DETECT_LANGUAGES) if lang]
    if len(known) < 2:
        known = [Language.ENGLISH, Language.HINDI]  # lingua needs at least two
    return LanguageDetectorBuilder.from_languages(*known).with_preloaded_language_models().build()


def _by_word_lists(message: str) -> str | None:
    words = normalise(message).split()
    if not words:
        return None
    scores = {language: sum(word in known for word in words) for language, known in WORDS.items()}
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    (best, best_score), (_, second_score) = ranked[0], ranked[1]
    if best_score == 0 or best_score == second_score:
        return None
    return best


def reply_language(message: str, conversation_language: str) -> str:
    """The language to reply in: the message's own, or the conversation's when unclear."""
    return detect(message) or conversation_language
