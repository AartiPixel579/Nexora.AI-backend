# 0037 - Write an answer to an unanswered question

- **Status:** Proposed (Aarti, 2026-12-28). Accepted when Kiran approves this PR.
- **Date:** 2026-12-28
- **Applies to:** core-service (knowledge candidates, analytics), chat-service (unanswered
  answers and conversation previews), dashboard (Learned answers, Conversations); contracts
  `core.yaml`, `chat.yaml`
- **Builds on:** 0013 (knowledge candidates, with its 2026-12-28 update), 0035 (handoff)

## Context
Until now an answer only reached Learned answers when a specialist resolved a handed-over
chat. When the assistant says "I don't know", the team sees the question (analytics,
Conversations) but has no way to teach the answer. The manager's mockup shows
"Write an answer" next to unanswered questions and "2 unanswered" in Conversations.

## Decision
1. **`POST /v1/knowledge-candidates`** `{question, answer}`: owner, admin and knowledge editor
   write an answer. It is a candidate with **`origin: written`** (no ticket, no
   conversation), `answered_by` = the writer, after the same privacy layers, and waits for
   review. Owners and admins approve it as usual (0013 update) and it becomes a
   `learned_answer` knowledge source. Handoff answers have `origin: handoff`.
2. **One answer waiting per question:** questions are grouped like unanswered questions in
   analytics (case and extra spaces do not matter, `question_key`). Writing an answer to a
   question that already has one waiting gives `409`: edit that one instead.
3. **`GET /v1/analytics/unanswered-questions`** gives each question its newest
   `learned_answer` `{id, status}` (or null), so the dashboard shows "Answer waiting" or
   "Answered" and nobody answers twice. Knowledge editors may read it now.
4. **chat-service** marks each assistant message it could not answer (`unanswered: true`,
   the same moment it reports the unanswered question to core) and gives each conversation
   its `first_question` and `unanswered_count`; `GET /v1/chat/conversations?unanswered=true`
   lists only conversations with unanswered messages. The dashboard shows "2 unanswered" and
   "Write an answer" under such a message.

## Consequences
- core migration `knowledge_candidates/0004_written_answers`: `origin`, `question_key`,
  nullable `ticket` and `conversation_id`, a check that handoff answers have a ticket and
  written ones do not. Older candidates keep no `question_key` (there were practically none:
  handoff started on 2026-12-28); a candidate gets one whenever it is saved.
- chat migration: `unanswered` on messages (older messages: false).
- Asked N times stays out of Learned answers itself; the unanswered list shows it.
