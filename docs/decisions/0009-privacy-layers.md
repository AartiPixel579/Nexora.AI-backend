# 0009 - Privacy layers 1-3 in platform-common (B17)

Status: accepted
Date: 2026-12-07

## Context
End users type personal data into the chatbot (names, phone numbers, Aadhaar, bank
details). It must be found and protected **before it is saved or sent to the AI model**.
Every service that handles text needs the same rules, so they live in platform-common
(`platform_common/privacy/`, decision 0002). Layers 4-6 (token vault B27, output scan,
...) are other tasks.

## Decision
1. **Layer 1 - keep only what is needed:** `keep_only(data, allowed_fields)` drops every
   field the tenant or form does not need; only field *names* are reported.
2. **Layer 2 - find personal data:** Microsoft Presidio with the spaCy model
   `en_core_web_lg` (English), set up explicitly instead of Presidio's defaults:
   - Types: `PERSON`, `EMAIL_ADDRESS`, `PHONE_NUMBER`, `CREDIT_CARD`, `IBAN_CODE`,
     `IP_ADDRESS`, `IN_AADHAAR`, `IN_PAN`, `IN_BANK_ACCOUNT`, `IN_IFSC`, `IN_UPI_ID`.
     No US-only checks; no dates, places, organisations or URLs ("Do you deliver to Pune
     on Monday?" must reach the chatbot unchanged).
   - Every number type is validated: Aadhaar (Verhoeff checksum, or 12 digits right after
     the word "Aadhaar" so a typo is still protected), card (Luhn), IBAN (checksum), PAN
     (strict format incl. holder type), phone (Google's phonenumbers).
   - Bank account numbers have no format, so they count only right after "account" /
     "a/c" / "acct"; such a number wins over a card match.
   - Phones: Indian numbers in any format; other countries only with the country code
     (`+44 ...`), because other countries' national rules match Aadhaar numbers.
   - spaCy is used only for person names; hits with digits or ID words ("My Aadhaar",
     "PAN ABCPK1234F") are dropped (typical spaCy mistakes).
   - **Other languages (update 2026-12-22, see below):** `protect(text, language=...)`.
     For `de`, `fr`, `es`, `hi` the English name model is not used; names are found only
     after a cue phrase. All other types are unchanged in every language.
   - Minimum score 0.6 (a parameter). Overlaps: the more specific type wins.
   - Email validation uses the bundled domain list, **offline** (Presidio would download
     it from the internet on first use).
   - The engine is built once per process (`warm_up()` at service start).
3. **Layer 3 - protect it:** per type `token` (default, `<PHONE_NUMBER_1>`, same value ->
   same token), `mask` (numbers keep the last 4 digits, `XXXX XXXX 5246`; names and emails
   are masked fully) or `remove` (`[removed]`). The real values are returned separately
   (`ProtectedText.tokens`, hidden from `repr`) for the token vault (B27).
4. **Findings never contain the text itself** (type, position, score only): safe to log.
5. **Installed as an extra** `platform-common[privacy]` (~600 MB with the model): only
   services that check text (chat, voice, core) install it. Layer 1 needs no extra.

## Consequences
- B21 (chat): install the extra in chat's Dockerfile, call `warm_up()` at start and
  `protect()` before saving a message or sending it to the AI model.
- CI's platform-common job installs the extra and runs the privacy tests with the real
  model.
- Later: a per-tenant allow-list for false alarms (e.g. product names detected as people),
  more Indian IDs (passport, voter ID). Other languages: see the update below.

## Update 2026-12-22 - names in German, French, Spanish and Hindi
**Problem.** `en_core_web_lg` knows only English. Since chat replies in the visitor's
language (B21), German text was masked word by word: "Wie heißt du?" -> "<PERSON_1> du?",
"Wie kann ich Ihnen helfen?" -> "<PERSON_1>?", also in the bot's answers (layer 6).

**Decision.**
1. `protect()` and `find_personal_data()` get `language=` (the text's language). The caller
   decides it; chat uses its `languages.py` (the language of each message, or `None`
   when unclear). `None`, `"en"` or any language not listed below: **exactly today's
   behaviour**.
2. For `de`, `fr`, `es`, `hi`: no spaCy names. A name is masked only right after a cue
   phrase (one list, `privacy/names.py`):
   - de: "mein Name ist", "ich heiße", "ich bin"
   - fr: "je m'appelle", "mon nom est", "je suis"
   - es: "me llamo", "mi nombre es", "soy"
   - hi: "mera naam", "main ... hoon", "मेरा नाम"

   After "mein Name ist" & co. the next 1-3 words are the name (any case). After the
   weak cues "ich bin", "je suis", "soy" only capitalised words count ("Ich bin Hans" yes,
   "ich bin müde" no); in German this also hides nouns like "Ich bin Kunde" (the safe side).
3. Emails, phones, IDs (Aadhaar, PAN, IFSC, UPI, bank account), cards, IBAN and IP
   addresses: unchanged for every language.
4. Chat uses it for the visitor's message (before saving and before the AI model) and for
   the bot's answer (layer 6).

**Known gap.** In `de` / `fr` / `es` / `hi` messages, **a name without a cue phrase is not
masked** ("Hier ist Hans, ..."). Numbers, emails and IDs still are. Accepted for now: the
English model masked ordinary words instead, which broke questions and answers.

**Later plan.**
- Per-language spaCy models for German, French and Spanish (`*_core_news_md`, about
  40-50 MB each) as the proper fix.
- Compare with spaCy's small multilingual model `xx_ent_wiki_sm` (one model for many
  languages, much less memory) before choosing: memory matters on the deployment.
- Hindi separately: spaCy has no official Hindi model; to be evaluated on its own.
- Each choice is a stack change and gets its own update of this record.
- Core re-protects texts it receives (usage questions, audit, tickets) with the English
  model; those callers should pass the language too (follow-up).

## Update 2026-12-22 (2) - company names in answers (Proposed, Kiran; for Aarti's review)
**Problem.** The English name model takes product and company names it does not know for
people. In the bot's answers (layer 6) that broke sentences: "Zephire Talent Studio is an AI
recruiting Studio by Pixelvyne.ai" -> "... Studio by <PERSON_1>"; "You can find Procyra
at ..." -> "You can find <PERSON_1> at ...".

**Decision.**
1. `protect()` and `find_personal_data()` get `known_text=` (texts that are not a visitor's
   data). A **name** found in the text that also appears in them - whole words, upper and
   lower case alike - is not treated as personal data.
2. Chat passes, for layer 6 on an answer: the knowledge passages used for that answer, the
   company's display name and the chatbot's name. Small-talk replies: the two names.
3. Only names. Emails, phone numbers, IDs, cards, IBAN and IP addresses are always
   protected, even when they are in the knowledge. Layer 2 on the visitor's message does
   not use `known_text` (a visitor's own name stays hidden).

**Why this is safe.** Layer 6 exists so that the bot never repeats a visitor's personal data.
A name that is already in the company's knowledge (a product, the company, a team member on
its website) is the company's published content, not something the visitor told us.

**Later.** The per-tenant allow-list stays on the "Later" list for names that are not in
the passages of an answer.

## Update 2026-12-29: names in other languages, and no names in answers (Aarti; Kiran to review)
**Problem.** The English name model ran on any language without cue phrases (and on
answers), so ordinary Portuguese words became names: "Cadastre-se no site" ->
"<PERSON_1> no site". The more languages, the more of this.

**Decision.**
1. **The English name model only for English** (language None or "en"). A language with cue
   phrases (`names.CUE_LANGUAGES`) finds names only after them; **any other language finds
   no names.** Emails, phones, cards, IBAN, IP and Indian IDs are found the same in every
   language.
2. `CUE_LANGUAGES` now comes from the phrase table itself. **Adding a language = its
   phrases in `STRONG_CUES`/`WEAK_CUES` (+ "and"/"from" words in `STOP_WORDS`) and tests.**
   Portuguese is added this way ("meu nome é", "me chamo", "sou").
3. **Layer 6 no longer looks for names in the chatbot's answers** (`protect(..., names=False)`):
   the model only ever sees the masked question, so it cannot know a visitor's name, and a
   "name" in an answer is a word of the company's own text. Numbers, emails, IDs and cards
   in answers are still hidden. `known_text` stays in platform-common (other callers may use
   it); chat no longer needs it.

**The gap.** In a language without cue phrases, a visitor's name typed in a message is not
hidden (before, the English model hid it sometimes, along with ordinary words). Closing it
for a language = adding its phrases (point 2).
