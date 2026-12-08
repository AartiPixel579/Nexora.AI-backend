# 0012 - Tickets for human handoff (B22)

Status: accepted
Date: 2026-12-08

## Context
When the chatbot cannot help (B23 escalation rules in chat-service), a human agent takes
over. Agents work in the dashboard (F06); the AI prepares a summary and a suggested reply
(B24) that is never sent on its own. Good answers may become knowledge later (B25).
API: `docs/openapi/core.yaml` (Tickets, Internal: tickets) and `docs/openapi/chat.yaml`
(agent-messages).

## Decision
1. **Two tenant tables with Row-Level Security:** `tickets` and `ticket_events` (the
   history). Statuses `open` (nobody assigned) -> `assigned` -> `resolved`; reopen goes
   back to `assigned` (or `open` without an assignee). Database rules: at most **one
   unresolved ticket per conversation**; `assigned` always has an assignee, `open` never.
2. **Every action is an event** (`created`, `assigned`, `unassigned`, `suggestion_added`,
   `reply_sent`, `resolved`, `reopened`) with the actor (user, service or system, name
   copied at that moment) and the data from the contract.
3. **Roles:** owner, admin, agent act; viewer only reads. An agent may only assign a
   ticket to themselves (not take one assigned to someone else, not unassign someone
   else's), and may only reply, resolve and reopen tickets assigned to them. Only active
   owners, admins and agents of the same company can be assignees.
4. **Replies** are delivered by core to chat-service
   (`POST /internal/v1/conversations/{id}/agent-messages`, service token, 10 s timeout).
   The `reply_sent` event is saved **only after** chat-service accepted it. chat-service
   unreachable or failing -> `503 service_unavailable`; it refuses (404/409, e.g. the
   conversation is closed) -> `409 conflict`. Nothing is recorded in both cases.
   `TICKET_REPLY_DELIVERY=log` (laptops, until chat-service has the endpoint, B19) only
   writes a log line - never the reply text - and records the event as usual.
5. **Privacy (B17):** the user receives the real reply, but the copy in the history, and
   resolve notes and reopen reasons, are protected first (`"call 98765 43210"` is stored as
   `"call <PHONE_NUMBER_1>"`). So core-service now installs Presidio + spaCy (same pins as
   platform-common's `privacy` extra); B25 needs them too. The model loads on first use.
6. **Internal endpoints** (chat-service only, service token with a tenant):
   `POST /internal/v1/tickets` returns the conversation's unresolved ticket with `200` if
   there is one (safe to retry; two rules at the same moment still make one ticket, the
   database rule decides), else creates one (`201`, event `created`).
   `PUT /internal/v1/tickets/{id}/suggestion` stores the AI summary and suggested reply.
7. **Knowledge:** `resolve` keeps `offer_as_knowledge` and `case_specific` in the
   `resolved` event; B25 creates the knowledge candidate from it.

## Consequences
- Contract change requested (Kiran): add `503 service_unavailable` to
  `POST /v1/tickets/{id}/replies`.
- The core image is about 1 GB bigger (spaCy model); the first privacy check in a process
  takes a few seconds.
- chat-service (B19) must implement the agent-messages endpoint; until then use
  `TICKET_REPLY_DELIVERY=log` locally.
