"""What the visitor reads when a person takes over the chat (decision 0035).

System messages, in the conversation's language (en, hi, es, fr, de; others: English).
{agent} is the specialist's name, {team} the query type's name as the company wrote it
("Billing"). Without a type name, the "team" wording is used without it.
"""

from __future__ import annotations

ASSIGNED, WAITING, RESOLVED, REOPENED = "assigned", "waiting", "resolved", "reopened"
EVENTS = (ASSIGNED, WAITING, RESOLVED, REOPENED)

TEXTS = {
    ASSIGNED: {
        "en": "{agent} has joined the chat.",
        "hi": "{agent} चैट में शामिल हो गए हैं।",
        "es": "{agent} se ha unido al chat.",
        "fr": "{agent} a rejoint la conversation.",
        "de": "{agent} ist dem Chat beigetreten.",
    },
    WAITING: {
        "en": (
            "Our {team} team is busy right now. Please stay here; someone will reply in this "
            "chat."
        ),
        "hi": "हमारी {team} टीम अभी व्यस्त है। कृपया यहीं रहें; कोई इसी चैट में जवाब देगा।",
        "es": (
            "Nuestro equipo de {team} está ocupado ahora mismo. Quédate aquí; alguien te "
            "responderá en este chat."
        ),
        "fr": (
            "Notre équipe {team} est occupée pour le moment. Restez ici : quelqu'un vous "
            "répondra dans cette conversation."
        ),
        "de": (
            "Unser {team}-Team ist gerade beschäftigt. Bitte bleib hier; jemand antwortet dir "
            "in diesem Chat."
        ),
    },
    RESOLVED: {
        "en": "{agent} has left the chat. You can keep asking me.",
        "hi": "{agent} चैट से चले गए हैं। आप मुझसे पूछते रह सकते हैं।",
        "es": "{agent} ha salido del chat. Puedes seguir preguntándome.",
        "fr": "{agent} a quitté la conversation. Vous pouvez continuer à me poser vos questions.",
        "de": "{agent} hat den Chat verlassen. Du kannst mich gern weiter fragen.",
    },
    REOPENED: {
        "en": "Your question was opened again; someone will reply here.",
        "hi": "आपका प्रश्न फिर से खोला गया है; कोई यहीं जवाब देगा।",
        "es": "Tu pregunta se ha abierto de nuevo; alguien te responderá aquí.",
        "fr": "Votre question a été rouverte ; quelqu'un vous répondra ici.",
        "de": "Deine Frage wurde wieder geöffnet; jemand antwortet dir hier.",
    },
}

# No type name ("Our team is busy...") and no agent name ("A team member has joined...")
NO_TEAM = {
    "en": "Our team is busy right now. Please stay here; someone will reply in this chat.",
    "hi": "हमारी टीम अभी व्यस्त है। कृपया यहीं रहें; कोई इसी चैट में जवाब देगा।",
    "es": (
        "Nuestro equipo está ocupado ahora mismo. Quédate aquí; alguien te responderá en "
        "este chat."
    ),
    "fr": (
        "Notre équipe est occupée pour le moment. Restez ici : quelqu'un vous répondra dans "
        "cette conversation."
    ),
    "de": (
        "Unser Team ist gerade beschäftigt. Bitte bleib hier; jemand antwortet dir in "
        "diesem Chat."
    ),
}
SOMEONE = {
    "en": "A team member",
    "hi": "टीम का एक सदस्य",
    "es": "Una persona del equipo",
    "fr": "Un membre de l'équipe",
    "de": "Ein Teammitglied",
}


def system_text(event: str, language: str, *, agent: str | None, team: str | None) -> str:
    language = language if language in TEXTS[event] else "en"
    if event == WAITING and not team:
        return NO_TEAM[language]
    name = agent or SOMEONE[language]
    return TEXTS[event][language].format(agent=name, team=team or "")
