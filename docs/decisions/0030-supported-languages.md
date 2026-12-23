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
