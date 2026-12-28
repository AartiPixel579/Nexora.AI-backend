# 0013 - Learning from agent answers: knowledge candidates (B25)

Status: accepted
Date: 2026-12-08

## Context
When an agent solves a ticket (B22), the answer may help other end users too. It must
not go into the chatbot's knowledge on its own: a knowledge editor reviews it first, and
answers that only fit one person (case-specific, or with personal data) must never be
added. API: `docs/openapi/core.yaml` (Knowledge candidates, `POST /v1/tickets/{id}/resolve`).

## Decision
1. **One tenant table with Row-Level Security:** `knowledge_candidates`. Statuses
   `pending` -> `approved` | `rejected`. Database rule: at most **one pending candidate
   per ticket**, so a ticket that is reopened and resolved again updates its candidate
   instead of making a second one. After a review, resolving again makes a new one.
2. **Created only by resolve**, when `offer_as_knowledge = true` and
   `case_specific = false` (no create endpoint, as in the contract).
   - **Answer:** all the agent's replies on the ticket, in order, from the ticket history.
     No reply -> nothing to learn -> no candidate.
   - **Question:** the conversation lives in chat-service, and core has no endpoint to read
     it. So the ticket's AI summary (B24) is used as the draft question; it may be empty.
     The knowledge editor fixes it with `PATCH`; approving without a question is
     `409 conflict`.
3. **Privacy (B17):** the question, the answer and review notes are saved only after
   `protect()`, so a real value is never stored, even when an editor types one. Personal
   data = what the scan finds **plus** placeholders already in the text (`<PHONE_NUMBER_1>`,
   because ticket replies are stored protected). This sets `contains_personal_data` and
   `personal_data_types`. Approve scans again and refuses with
   `422 personal_data_detected` (details: the types) until the editor removes it.
4. **Approve** creates a knowledge source of type `learned_answer` with
   `content = {question, answer}`, straight to `approved` (approving the candidate is the
   review), `created_by = null` (the system), `approved_by` = the reviewer. Then it
   queues the normal `ingestion.ingest_source` job after commit (decision 0006). Each
   approval is a new source (learned answers have no versions); deleting it uses the
   normal knowledge-source delete.
5. **Reject** only records the reviewer and note: no source, no job, so it can never
   reach search.
6. **Roles:** owner, admin and knowledge_editor for all endpoints. Only `pending`
   candidates can be edited, approved or rejected (`409 conflict` otherwise). The row is
   locked during an action, so two reviewers cannot approve the same candidate twice.

## Consequences
- B16 (Kiran): the worker must handle `type = learned_answer` using `content` from
  `GET /internal/v1/knowledge-sources/{id}` (celery-tasks.md, step 3). Until then,
  approved learned answers stay `approved` and are not searchable yet.
- Suggested contract change (later, Kiran): let chat-service send the end user's question
  when it opens a ticket (`InternalCreateTicketRequest.question`), so the draft question
  no longer depends on the AI summary.
- F07 (dashboard review screen) uses these endpoints.

## Update 2026-12-28: owners and admins approve; who answered (Aarti)
From the manager's BRD (roles table and the Learned answers screen), agreed with Aarti:
- **Approve and reject: owner and admin only.** Knowledge editors still list, read and edit
  candidates (they draft, an owner or admin decides), as for knowledge sources (0027).
  `x-roles` of `.../approve` and `.../reject` is `[owner, admin]`; a knowledge editor gets
  `403`. The bell's "A learned answer is waiting for review" goes to owners and admins only
  and opens `/learned-answers` (the dashboard's new page).
- **`answered_by`** (UserRef, nullable) on `KnowledgeCandidate`: the teammate who resolved the
  ticket and offered the answer, saved by `POST /v1/tickets/{id}/resolve` (a reopened and
  resolved-again ticket updates it). Migration `knowledge_candidates/0003_candidate_answered_by`;
  older candidates have `null` (no guess from the ticket's assignee).
- Unchanged: "Asked N times" is not counted in this version (0035). `query_type` on the
  candidate comes with Kiran's core work for 0035.
