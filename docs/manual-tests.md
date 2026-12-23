# Manual end-to-end tests (B34)

One walk through the whole product as clients use it: dashboard, website reading, the chat
widget, the history, two companies side by side. The services' own tests (CI) check each
service alone; this checks that they work **together on the deployment**.

**When:** after a bigger deploy, before a demo, and before closing B34. One round takes
about an hour.

**Record a round:** copy the tables into the PR or issue, fill in **Result** (pass / fail +
one line), and open an issue for every fail with the step id (e.g. "M4.3 fails: ...").

## Rules for testing
- **Public, non-confidential test documents and websites only** (the demo uses a free
  Gemini key: Google may use what it reads). No client documents.
- **No real Aadhaar, PAN or other personal numbers** (decision 0024 point 8 is still open).
  Use made-up data such as "Ravi Kumar", "ravi@example.com", "+91 98765 43210".
- **Screenshots:** never of keys (`pk_`, `sk_`), passwords, `.env` files, the Network tab's
  Request Headers or the Payload of login/register requests.
- Use **two companies**: A (the main one) and B (only to check isolation), each with its
  own owner, ideally in two browsers (or a private window).

## Addresses

| What | Address |
|---|---|
| Dashboard | https://nexora-dashboard-lime.vercel.app/ |
| Widget test page | https://nexora-widget.vercel.app/ |
| Health checks | `<dashboard>/api/core/health/`, `/api/forms/health/`, `/api/chat/health/` |

## M1. Services are up

| Id | Step | Expected | Result |
|---|---|---|---|
| M1.1 | Open the three health checks (dashboard addresses above) | Each answers `{"status": "ok", ...}` | |
| M1.2 | Widget test page | The backend status shows no error | |

## M2. Sign-up, login, team

| Id | Step | Expected | Result |
|---|---|---|---|
| M2.1 | Register company A with a new owner | Logged in; Home shows the company name | |
| M2.2 | Log out, log in again; then try a wrong password | Login works; wrong password gives a clear message, no detail about the account | |
| M2.3 | Team: add an admin, an agent and a viewer | Each appears with its role | |
| M2.4 | Log in as the viewer | Can see, but no add/change/delete buttons anywhere | |
| M2.5 | As owner: deactivate the viewer, then try to log in as the viewer | Login refused | |
| M2.6 | Register company B with its own owner (second browser) | Its own empty dashboard | |

## M3. Branding and settings

| Id | Step | Expected | Result |
|---|---|---|---|
| M3.1 | As owner: change the chatbot name and the main colour, save | Saved; the widget shows the new name and colour (new chat) | |
| M3.2 | Branding history: use an older version again | The old name/colour are back; history shows a new version | |
| M3.3 | Website reading (owner): set depth 11, then pages 0 | Both refused with a message; Save stays disabled | |
| M3.4 | Website reading: set depth 3, pages 50, save | Saved | |
| M3.5 | As admin: open Branding | Website reading is shown but greyed out: "Only the owner can change these." | |

## M4. Knowledge: documents and websites

| Id | Step | Expected | Result |
|---|---|---|---|
| M4.1 | Add a public PDF (a few pages, with a fact you can ask about) | Listed; waits for approval if added by a non-approver | |
| M4.2 | Approve it | Queued -> Processing -> Ready (or Partially ready, then Ready); "pieces" count shown | |
| M4.3 | Preview the document | The text is readable; headings and tables look right | |
| M4.4 | Add a public website (e.g. the company's own) and approve | Ready; number of pages within the limits from M3.4 | |
| M4.5 | The website has PDF or Word files linked on its pages | They are read too (ask about their content in M5) | |
| M4.6 | Upload a password-protected or broken PDF | Failed, with a message that says why | |
| M4.7 | Edit a source and save a new version; then use the older version again | Versions listed; the older one becomes live (after approval where the page asks for it) | |
| M4.8 | Delete a source | Gone from answers (ask about it in the widget: "don't know") | |

## M5. Chat widget (company A, new chat each block)

| Id | Step | Expected | Result |
|---|---|---|---|
| M5.1 | `hello` | Greeting with the chatbot's name; no sources, no "According to the data" | |
| M5.2 | A question about the PDF's fact | Correct answer from the document | |
| M5.3 | A follow-up without repeating the topic ("and what about this?") | Understands what "this" means | |
| M5.4 | A question about the website | Correct answer | |
| M5.5 | "Give me a link to ..." (a page of the website) | A clickable link from the website; opens in a new tab | |
| M5.6 | A question about something not in the knowledge ("tell me about cars") | "I don't have information about that" (or similar), nothing invented | |
| M5.7 | Same in German, French, Spanish, Hindi (`Hallo, wie geht es dir?`, `Bonjour !`, `¿Qué es ...?`, `नमस्ते`) | Reply in the language of each message | |
| M5.8 | `My name is Ravi Kumar, call me on +91 98765 43210` | Your message shows `<PERSON_1>` and `<PHONE_NUMBER_1>`; the answer never repeats them | |
| M5.9 | Product and company names in answers (e.g. "what is <product>?") | Names shown whole, no `<PERSON_1>` for products | |
| M5.10 | Network tab (F12), the `messages` request, **Response** tab only | `"sources": []` for the widget | |
| M5.11 | Reload the page; open a new tab | Same tab: the chat is still there; new tab: a new chat | |

## M6. Dashboard history and audit

| Id | Step | Expected | Result |
|---|---|---|---|
| M6.1 | As owner: Conversations | The chats from M5 are listed, newest first, with message counts | |
| M6.2 | Open one | Messages in order; under each answer its sources (document + page, website + link) | |
| M6.3 | Filters: status, "From where", dates | The list follows the filters | |
| M6.4 | As agent: Conversations | Same as owner | |
| M6.5 | As admin and as viewer | No Conversations link; the page says "no access" | |
| M6.6 | As owner: Audit log | "conversation viewed" entries from M6.2/M6.4 (who, which conversation; no message text) | |
| M6.7 | Analytics | Questions from M5 counted (and M5.6 as unanswered, where the page shows that) | |
| M6.8 | Notification bell (as approver) | Shows the approvals and changes from M4 | |

## M7. Forms (templates only until B26 part 2)

| Id | Step | Expected | Result |
|---|---|---|---|
| M7.1 | Forms: create a template with a few fields (text, email, pan) and a public PDF | Saved as version 1; `pan` is always sensitive | |
| M7.2 | Change a field and save | Version 2 | |
| M7.3 | Archive; then try to change it | Archived; changing is refused ("Restore it first") | |
| M7.4 | Restore | Active again, same version | |
| M7.5 | Delete permanently while active; then archive and delete permanently | First refused ("Archive the template first"); then gone | |
| M7.6 | Audit log | Template created / updated / archived / restored / deleted, with who | |

## M8. Two companies stay apart

| Id | Step | Expected | Result |
|---|---|---|---|
| M8.1 | Company B: Knowledge, Conversations, Forms, Audit log | None of company A's sources, chats, templates or entries | |
| M8.2 | Company B's widget (its own publishable key): ask about A's PDF fact | "Don't know"; never A's answer | |
| M8.3 | Copy a URL of A's source or conversation (dashboard address bar) into B's browser | "Not found", no data | |
| M8.4 | A's publishable key used from a website not in its allowed domains | The chat refuses to start there (no answers) | |

## M9. Later, when built
- **Passwords (0029):** password rules, temporary passwords ("Choose a new password" first;
  forms and chat refuse the login until then), forgot password email and link (once, 1 hour),
  reactivate a teammate.
- **Forms in the chat (B26 part 2, B28):** a visitor fills a form, sensitive values masked
  everywhere, the filled document, keeping times (0024).
- **Voice (phase 2).**
