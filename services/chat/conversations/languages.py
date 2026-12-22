"""Which language did the visitor write in? (en, hi, es, fr, de)

The chatbot replies in the language of each message, not the conversation's start language:
"Hallo, wie geht es dir?" in a conversation started in English gets a German reply. The AI
model already does this for its answers (rule "answer in the same language"); this is for
the replies we write ourselves - small talk ("hello", "thanks"), "I don't have information
about that" and "I can't answer right now" - and as the model's fallback language.

How: Devanagari letters mean Hindi; otherwise the message's words are compared with short
lists of common words of each language (Hindi also as typed in Latin letters: "aap kaise
ho"). Only a clear winner counts; otherwise None, and the conversation's language is used.
No library and no AI call: it runs for every message.
"""

from __future__ import annotations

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


def detect(message: str) -> str | None:
    """'Hallo, wie geht es dir?' -> 'de'; 'नमस्ते' -> 'hi'; 'ok' -> None (not clear)."""
    if any("\u0900" <= char <= "\u097f" for char in message):
        return "hi"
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
