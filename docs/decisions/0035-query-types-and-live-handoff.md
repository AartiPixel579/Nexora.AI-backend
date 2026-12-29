# 0035 - Query types and live handoff to an available specialist

- **Status:** Proposed (Kiran, 2026-12-28; manager's request, screens from the redesign
  "Handoff inbox" and "Team and query types"). Accepted when Aarti approves this PR.
- **Date:** 2026-12-28
- **Applies to:** core-service, chat-service, dashboard, widget; contracts `core.yaml`,
  `chat.yaml`
- **Builds on:** 0012 (tickets), 0013 (learned answers), 0014 (audit), 0028 (bell),
  0030 (languages), 0031 (hidden features)

## Context
The manager: "The owner defines the query types (for example technical, business, pricing).
Nexora.ai classifies each complex question into one of them and hands it to that type's
specialist. Learned answers is the feedback loop: when a person answers a handed-off question,
that answer is reviewed and added to the knowledge, so Nexora.ai can answer it next time."
Tickets (0012) and learned answers (0013) exist in core, but chat-service never opens a ticket,
tickets have no type, and there is no inbox. Agreed with the team (2026-12-28): the reply
comes only in the chat (no email), at once, from a person who is available now; no reply-time
text; no "write an answer" without a handoff and no "asked N times" in this version.

## Decision
1. **Query types** (core, tenant table with RLS): name (1-50 characters, unique in the
   company), a one-line description (1-300) and an example question (0-300) - the AI sorts by
   these - and its **specialists** (teammates). At most 20 per company. Owners and admins
   create, change and delete them; every change is audited (`query_type.created`, `.updated`,
   `.deleted`).
2. **"General" exists in every company** (created with the company and for existing ones by
   the migration): for questions that fit no other type. It can be renamed and described but
   not deleted (409). While it has no specialists, its questions go to the company's owners.
3. **Specialists are owners or Handoff specialists.** The role `agent` keeps its code name and
   is shown as **"Handoff specialist"**. Admins and knowledge editors cannot be specialists
   (400): specialists read conversations, which only owners and agents may (`chat.yaml`,
   "chat conversations and history"). Deleting a type with open tickets moves them to General.
4. **Available** = the specialist switched "Available" on in the dashboard **and** the dashboard
   checked in within the last 2 minutes (it checks in every 30 seconds while open).
   `PUT /v1/auth/me/availability {available}` and `POST /v1/auth/me/heartbeat`; `Me` and
   `User` show `available` (the switch) and `online` (checked in recently).
5. **When chat-service hands over** (only while `human_handoff` is enabled and not hidden):
   - no answer in the knowledge (`no_good_answer`);
   - the visitor asks for a person (`user_requested`), also with the widget's
     "Talk to the team" action (`POST /v1/chat/conversations/{id}/handoff`, existing);
   - a sensitive topic: complaint, refund or money back, legal threat, cancelling a contract,
     a safety problem (`sensitive_topic`).
   The second and third are marked by the same AI call that writes the answer (no extra call
   per message). Only when it hands over, one more AI call sorts the question into a query type
   (by name, description and example; "General" if none fits) and writes **Mira's summary**
   (two or three sentences: what was asked and why the bot could not answer).
   How it is built (chat-service `handoff.py`): while `human_handoff` is on, the answer and
   small-talk prompts ask for one extra line `[[HANDOFF:person|sensitive|no_answer]]`, which
   is removed before anything is saved or shown. The summary is written in English for the
   team and sent with `PUT /internal/v1/tickets/{id}/suggestion` (`suggested_reply` is now
   optional). If the sorting call fails, the question still goes to "General" without a
   summary; if core cannot open the ticket, the visitor gets the usual answer and nothing is
   handed over ("Talk to the team" answers `503`). "General" is shown to the visitor as
   "our team", other types by their name ("our Billing team").
6. **Routing (core, at ticket creation):** the ticket gets its query type and is assigned at
   once to the type's **available** specialist with the fewest unresolved tickets (ties: the
   one who waited longest since their last assignment). Nobody available: the ticket stays
   `open` in that type's queue; every specialist of the type sees it and can take it
   ("assign to me"); when one switches Available on, they do not get old tickets
   automatically - they take them. Bell: `ticket_assigned` (to the assignee) and
   `ticket_waiting` (to every specialist of the type, while it is open).
7. **The visitor, only in the chat:** chat-service writes system messages in the
   conversation's language: "I'm connecting you with our {type} team…", then
   "{name} has joined the chat." or "Our {type} team is busy right now. Please stay here;
   someone will reply in this chat.", and on resolve "{name} has left the chat. You can keep
   asking me." While the conversation is `handed_off`, the visitor's messages go to the
   specialist and the bot does not answer (existing `202`). core tells chat-service about
   joined / resolved / reopened / type changed with
   `POST /internal/v1/conversations/{id}/handoff-events`.
8. **Live updates without new libraries:** the widget asks
   `GET /v1/chat/conversations/{id}/messages?after=<time>` every 3 seconds while handed off;
   the inbox reloads every 5 seconds.
9. **Handoff inbox:** `GET /v1/tickets` gets `query_type_id` and `mine=true` (my types or
   assigned to me). Handoff specialists see only tickets of their types, assigned to them,
   or from before this decision (no type; every agent saw them) - 404 for others; owners and admins see all (admins read tickets but not the chat, as
   today). `POST /v1/tickets/{id}/query-type` changes the type and routes again (owners,
   admins, and specialists of the current type); event `query_type_changed`. Replies and
   resolve work as in 0012.
10. **Learned answers:** unchanged flow (0013): resolve with "offer as knowledge" (ticked by
    default in the inbox) creates a candidate. The candidate's question is now the visitor's
    question that chat sends when it opens the ticket (`question`, masked), not the summary;
    candidates show the ticket's query type.
11. **Demo:** `HIDDEN_FEATURES` loses `human_handoff`, `learned_answers` and `agent_role` once
    all parts are merged and tested end to end; `viewer_role` and `forms` stay hidden.

## Consequences
- Contracts: `core.yaml` (query types, availability, ticket type and question, inbox filters,
  change type, bell kinds, role label), `chat.yaml` (`handoff-events`, `after`, `escalated`).
- core: `query_types`, `query_type_specialists`, `users.available`, `users.last_seen_at`,
  `tickets.query_type_id`, `tickets.question`; migration adds "General" to every company.
- chat-service: hand-over rules, sorting, summary, system messages, `handoff-events`.
  `conversations.ticket_id` (the open ticket), `messages.agent_id` / `agent_name` (who
  wrote an agent message) and `messages.event_id` (a retried event writes nothing).
  A specialist's reply is stored as written (the visitor must read the real details; core
  keeps the masked copy, 0012); the visitor's messages stay masked.
- Dashboard: Team and query types page, Available switch, Handoff inbox; widget: system
  messages and polling while handed off.
- AI cost: one extra AI call per handed-over question (sorting + summary together).
- Not in this version: email to the visitor, reply-time promise, writing an answer without a
  handoff, counting how often a question was asked.

## Order of work (one PR each)
1. This decision + contracts.
2. core: query types, specialists, availability, routing, inbox filters, bell.
3. chat-service: hand-over rules, sorting, summary, system messages, handoff-events, `after`.
4. Dashboard: Team and query types, Available switch, Handoff inbox.
5. Widget: system messages and polling while handed off.
6. Learned answers page: query type badge and tabs.

## Update (first live test, 2026-12-29)
Hand-over needs **both** switches: the platform's (`human_handoff` not in `HIDDEN_FEATURES`)
and the company's own `enabled_features.human_handoff`, which every company starts with off.
The dashboard had no place to switch the company's on, so the chat said "I don't know" even
with query types and specialists set up. The dashboard now has the switch on the Query types
card (owners and admins, `branding.edit`; frontend decision 0013). No backend change.

## Update 2 (live test, 2026-12-29): polling without Origin
The widget's polling (`GET …/messages?after=`, `GET /v1/chat/conversations/{id}`) got `403`
on the deployment: browsers send no `Origin` header on a GET to their own site, and a
publishable key is only accepted with an allowed website. chat-service now takes the website
from the `Referer` (its scheme, host and port only) when `Origin` is missing; an `Origin`
header still wins, and without both the key is refused as before. The conversation token is
still needed for every widget read.
