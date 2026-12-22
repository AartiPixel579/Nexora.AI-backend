"""Small talk: "hello", "how are you", "thanks", "bye", "who are you" (B21).

Searching the company's knowledge for "hello" finds nothing useful, so without this the
visitor got "Sorry, I don't have information about that yet". Two steps:

1. classify(): the usual short phrases in the five languages are recognised here, before the
   search, and answered with a fixed friendly reply (fast, no AI call, no search).
2. Anything else that the search finds nothing for goes to the AI model with SMALL_TALK_RULES
   (answer.py): small talk gets a short friendly reply, everything else exactly NO_ANSWER,
   which becomes the usual "don't know" message. So "hey there!!", "good morning :)" or
   "namaste ji" are answered kindly, and company facts are still never guessed.

Only a whole message counts as small talk: "hi, what are your prices?" is a question and
goes to the search as before.
"""

from __future__ import annotations

import re
import unicodedata

GREETING, HOW_ARE_YOU, THANKS, GOODBYE, WHO_ARE_YOU = (
    "greeting", "how_are_you", "thanks", "goodbye", "who_are_you",
)  # fmt: skip

# Whole messages (after normalising: lower case, no punctuation or emoji, single spaces)
PHRASES = {
    GREETING: {
        # en
        "hi",
        "hello",
        "hey",
        "hii",
        "hiii",
        "helo",
        "hello there",
        "hi there",
        "hey there",
        "good morning",
        "good afternoon",
        "good evening",
        "greetings",
        "yo",
        # hi (Devanagari and Latin)
        "नमस्ते",
        "नमस्कार",
        "हेलो",
        "हाय",
        "namaste",
        "namaskar",
        "namaste ji",
        # es / fr / de
        "hola",
        "buenos dias",
        "buenas tardes",
        "buenas noches",
        "bonjour",
        "bonsoir",
        "salut",
        "coucou",
        "hallo",
        "guten morgen",
        "guten tag",
        "guten abend",
        "servus",
        "moin",
    },
    HOW_ARE_YOU: {
        "how are you",
        "how are you doing",
        "how r u",
        "how are u",
        "hows it going",
        "how is it going",
        "whats up",
        "sup",
        "आप कैसे हैं",
        "कैसे हो",
        "kaise ho",
        "aap kaise hain",
        "kya haal hai",
        "como estas",
        "que tal",
        "comment ca va",
        "ca va",
        "comment allez vous",
        "wie gehts",
        "wie geht es dir",
        "wie geht es ihnen",
    },
    THANKS: {
        "thanks",
        "thank you",
        "thank you so much",
        "thanks a lot",
        "thx",
        "ty",
        "ok thanks",
        "okay thanks",
        "great thanks",
        "thanks a lot for your help",
        "धन्यवाद",
        "शुक्रिया",
        "dhanyavad",
        "dhanyawad",
        "shukriya",
        "gracias",
        "muchas gracias",
        "merci",
        "merci beaucoup",
        "danke",
        "danke schon",
        "vielen dank",
    },
    GOODBYE: {
        "bye",
        "goodbye",
        "bye bye",
        "see you",
        "see you later",
        "good night",
        "अलविदा",
        "फिर मिलेंगे",
        "alvida",
        "adios",
        "hasta luego",
        "au revoir",
        "tschuss",
        "auf wiedersehen",
    },
    WHO_ARE_YOU: {
        "who are you",
        "what are you",
        "what is your name",
        "whats your name",
        "are you a bot",
        "are you human",
        "are you a robot",
        "आप कौन हैं",
        "तुम कौन हो",
        "aap kaun hain",
        "tum kaun ho",
        "quien eres",
        "como te llamas",
        "qui es tu",
        "qui etes vous",
        "wer bist du",
        "wer sind sie",
    },
}
# "hi, how are you?" -> greeting + how are you: answered as "how are you"
_COMBINED_ORDER = (WHO_ARE_YOU, HOW_ARE_YOU, THANKS, GOODBYE, GREETING)
MAX_WORDS = 8

REPLIES = {
    GREETING: {
        "en": "Hello! I'm {bot}, {company}'s assistant. How can I help you today?",
        "hi": "नमस्ते! मैं {bot} हूँ, {company} का सहायक। मैं आज आपकी क्या मदद कर सकता हूँ?",
        "es": "¡Hola! Soy {bot}, el asistente de {company}. ¿En qué puedo ayudarte hoy?",
        "fr": "Bonjour ! Je suis {bot}, l'assistant de {company}. Comment puis-je vous aider ?",
        "de": "Hallo! Ich bin {bot}, der Assistent von {company}. Wie kann ich helfen?",
    },
    HOW_ARE_YOU: {
        "en": "I'm doing well, thank you for asking! How can I help you today?",
        "hi": "मैं ठीक हूँ, पूछने के लिए धन्यवाद! मैं आपकी क्या मदद कर सकता हूँ?",
        "es": "¡Muy bien, gracias por preguntar! ¿En qué puedo ayudarte?",
        "fr": "Je vais bien, merci de demander ! Comment puis-je vous aider ?",
        "de": "Mir geht es gut, danke der Nachfrage! Wie kann ich helfen?",
    },
    THANKS: {
        "en": "You're welcome! Is there anything else I can help you with?",
        "hi": "आपका स्वागत है! क्या मैं किसी और चीज़ में आपकी मदद कर सकता हूँ?",
        "es": "¡De nada! ¿Puedo ayudarte con algo más?",
        "fr": "Avec plaisir ! Puis-je vous aider pour autre chose ?",
        "de": "Gern geschehen! Kann ich sonst noch helfen?",
    },
    GOODBYE: {
        "en": "Goodbye! Feel free to come back any time you have a question.",
        "hi": "अलविदा! जब भी कोई सवाल हो, फिर से पूछिए।",
        "es": "¡Hasta luego! Vuelve cuando tengas alguna pregunta.",
        "fr": "Au revoir ! Revenez quand vous avez une question.",
        "de": "Auf Wiedersehen! Melde dich gern, wenn du eine Frage hast.",
    },
    WHO_ARE_YOU: {
        "en": "I'm {bot}, {company}'s virtual assistant. I answer questions about {company} "
        "from its information. What would you like to know?",
        "hi": "मैं {bot} हूँ, {company} का वर्चुअल सहायक। मैं {company} की जानकारी से आपके "
        "सवालों के जवाब देता हूँ। आप क्या जानना चाहेंगे?",
        "es": "Soy {bot}, el asistente virtual de {company}. Respondo preguntas sobre "
        "{company}. ¿Qué te gustaría saber?",
        "fr": "Je suis {bot}, l'assistant virtuel de {company}. Je réponds aux questions sur "
        "{company}. Que voulez-vous savoir ?",
        "de": "Ich bin {bot}, der virtuelle Assistent von {company}. Ich beantworte Fragen zu "
        "{company}. Was möchtest du wissen?",
    },
}

# When core could not tell the bot's or the company's name (core down): no names
WITHOUT_NAMES = {
    GREETING: {
        "en": "Hello! How can I help you today?",
        "hi": "नमस्ते! मैं आज आपकी क्या मदद कर सकता हूँ?",
        "es": "¡Hola! ¿En qué puedo ayudarte hoy?",
        "fr": "Bonjour ! Comment puis-je vous aider ?",
        "de": "Hallo! Wie kann ich helfen?",
    },
    WHO_ARE_YOU: {
        "en": "I'm a virtual assistant. I answer questions from the company's information. "
        "What would you like to know?",
        "hi": "मैं एक वर्चुअल सहायक हूँ। मैं कंपनी की जानकारी से सवालों के जवाब देता हूँ। "
        "आप क्या जानना चाहेंगे?",
        "es": "Soy un asistente virtual. Respondo preguntas con la información de la empresa. "
        "¿Qué te gustaría saber?",
        "fr": "Je suis un assistant virtuel. Je réponds aux questions avec les informations de "
        "l'entreprise. Que voulez-vous savoir ?",
        "de": "Ich bin ein virtueller Assistent. Ich beantworte Fragen mit den Informationen "
        "des Unternehmens. Was möchtest du wissen?",
    },
}

_SPACES = re.compile(r"\s+")


def normalise(text: str) -> str:
    """'Hello!! 😊' -> 'hello'; 'Danke schön' -> 'danke schon'; 'What's up?' -> 'whats up'.
    Devanagari letters and signs are kept (only accents of Latin letters are removed)."""
    text = text.casefold().replace("'", "").replace("’", "")
    kept = []
    for char in unicodedata.normalize("NFKD", text):
        category = unicodedata.category(char)
        if category == "Mn" and not ("\u0900" <= char <= "\u097f"):
            continue  # an accent on a Latin letter: é -> e
        kept.append(char if category[0] in "LMN" else " ")
    return _SPACES.sub(" ", unicodedata.normalize("NFC", "".join(kept))).strip()


def classify(message: str) -> str | None:
    """The kind of small talk if the WHOLE message is small talk, else None."""
    text = normalise(message)
    if not text or len(text.split()) > MAX_WORDS:
        return None
    for kind, phrases in PHRASES.items():
        if text in phrases:
            return kind
    # Two short parts, e.g. "hi how are you", "thanks bye", "hello who are you"
    words = text.split()
    found = set()
    for cut in range(1, len(words)):
        first, second = " ".join(words[:cut]), " ".join(words[cut:])
        kinds = [k for part in (first, second) for k, p in PHRASES.items() if part in p]
        if len(kinds) == 2:
            found.update(kinds)
    for kind in _COMBINED_ORDER:
        if kind in found:
            return kind
    return None


def reply(kind: str, language: str, *, bot: str, company: str) -> str:
    """The friendly reply in this language (languages.reply_language(); English if we have
    no text for it)."""
    texts = REPLIES[kind]
    if (not bot or not company) and kind in WITHOUT_NAMES:
        texts = WITHOUT_NAMES[kind]
    template = texts.get(language, texts["en"])
    return template.format(bot=bot, company=company)
