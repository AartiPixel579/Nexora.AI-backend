# 0030 - The chatbot speaks five languages

- **Status:** Accepted (Aarti, with the manager, 2026-12-23)
- **Date:** 2026-12-23
- **Applies to:** core-service (tenant settings), dashboard (Branding), contract `core.yaml`
- **Builds on:** B12 (tenant settings with versions), 0025 (fixing old values when read)

## Context
Branding let a company tick 15 languages and type any other code ("pt-BR"). The chat
service only understands five of them (greetings, small talk, "I don't know" answers,
language detection), so a company that chose Tamil got a chatbot that pretends to speak it.

## Decision
1. **Supported: English (`en`), Hindi (`hi`), German (`de`), Spanish (`es`), French (`fr`).**
   A company picks one or more and one of them as the default. No regional codes (`en-IN`).
2. **core refuses anything else** when settings are saved (400 `validation_error`, the message
   lists the five). Upper case is accepted and saved in lower case. The contract has one
   `Language` list (enum) used by the settings, the update request and the widget config.
3. **Older settings are fixed when read, history is not rewritten** (same as the crawl limits,
   0025): `en-IN` becomes `en`, other codes are dropped, English if nothing is left, and a
   default that was dropped becomes the first language left. Dashboard, chat-service and the
   widget all get the fixed list; the next save stores it.
4. **Dashboard:** five tick boxes, no "other language code" box.
5. The list is in one place per side: `tenant_settings/languages.py` (core) and
   `LanguagesField.tsx` (dashboard). Adding a language later = chat-service support first,
   then this decision updated, then both lists and the contract.

## Consequences
- No change in chat-service, forms or platform-common: chat already checks the visitor's
  language against the tenant's list from core.
- Other services may keep the old list in their cache for up to 5 minutes after the deploy.

## Update 2026-12-24: the visitor's language, no default to choose (Kiran)
- **chat-service remembers the visitor's language.** Each reply already followed the language
  of its own message. Now the conversation's language also changes to the language of the
  visitor's last message whose language is clear ("Hallo" -> German), so a later "ok" or
  "123" is answered in German too, not in the company's default.
- **Dashboard:** the "Default language" choice is removed from Branding and onboarding. The
  dashboard keeps `default_language` valid by itself (the current one while it is still
  ticked, otherwise the first ticked language). It is used only before the visitor writes
  anything clear. The welcome message is shown as typed in Branding.

## Update 2026-12-24: new companies speak all five (Aarti)
- Branding > Languages is hidden in the dashboard for now (frontend decision 0006 update), so
  a company cannot change its languages itself.
- **A new company starts with all five languages** (`en`, `hi`, `de`, `es`, `fr`), default
  `en`, instead of English only; the chatbot follows each visitor's language among them.
- Companies that already saved settings keep their list (no data change); changing it is
  still possible through the API.

## Update 2026-12-29: recognising the visitor's language (Aarti; Kiran to review)
**Problem.** "Háblame del sitio web Hello." was taken for English: our short word lists know
"hello" but not "háblame", "sitio" or "web". The model was told "if unsure, use English",
the passages were a Portuguese page, and the answer came in Portuguese. The privacy layer
then ran the English name model on Portuguese text ("<PERSON_1> no site").

**Decision.**
1. chat-service recognises the language with **lingua** (`lingua-language-detector`,
   approved by Aarti): offline statistical models, no AI call, a few milliseconds, about
   50 MB of memory. It counts when it is sure (confidence 0.5, 0.2 ahead of the next
   language); short messages ("Hello", "merci") and Hindi typed in Latin letters
   ("aap kaise ho") are still decided by the word lists, Devanagari still means Hindi.
2. **Which languages it knows is a setting**, `CHAT_DETECT_LANGUAGES` (ISO 639-1 codes; the
   default has 26). Adding a language for recognition = adding its code, no code change.
3. The model is told to answer in the language of the question ("most likely Spanish"),
   even when the passages are in another language, translating them.
4. Our own fixed replies (small talk, "I don't know") exist in the five languages; another
   language gets them in English until they are translated.

**Supporting a new language fully, later:** its code in `CHAT_DETECT_LANGUAGES`, its name
phrases in platform-common `privacy/names.py` (decision 0009), its fixed replies in chat,
then this decision's tenant list (points 3-5 above).
