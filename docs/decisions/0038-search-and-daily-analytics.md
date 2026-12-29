# 0038: Search sources and conversations; analytics per day and answer rate

- **Status:** Accepted (Aarti, 2026-12-28). Kiran reviews the chat part.
- **Why:** The redesign mockup (`Nexora.ai_redesign_all_screens.html`) has a search box on
  Knowledge and Conversations, a "Conversations by day" chart and an "Answer rate" card on
  Analytics. The manager reviews the new version.

## Decision

1. **Knowledge:** `GET /v1/knowledge-sources?search=` finds words (any case) in the name,
   the website address or the file name. It works together with `status` and `type`. At most
   200 characters; blank means no search.
2. **Conversations (chat-service):** `GET /v1/chat/conversations?search=` lists the
   conversations with a visitor, Mira or teammate message containing the words (any case).
   It searches the stored text, where the privacy layers have already masked personal
   details, so a phone number or email never matches. At most 200 characters.
3. **Answer rate:** `AnalyticsSummary.answer_rate` = (visitor messages − unanswered
   questions) ÷ visitor messages, from 0 to 1, rounded to 3 decimals. It is null when there
   are no messages. Small talk counts as answered.
4. **Per day:** `GET /v1/analytics/daily?from&to&tz` returns every day of the period with
   conversations, messages and unanswered questions (0 on quiet days), oldest first.
   - Days are counted in the IANA time zone `tz` (default UTC). The dashboard sends the
     browser's time zone.
   - `to` is not included. Without from/to the period is the current month until now.
   - At most 93 days. A longer period or an unknown time zone is a `400`.
   - The same permission as the other analytics: analytics.view.
5. Nothing is stored: the counts come from the usage events core already keeps (decision
   0021). No new tables, no new libraries.

## Update 2026-12-29: the time zone as a UTC offset

The core image (python:3.12-slim) has no time zone data, so names like `Asia/Calcutta` (what
Chrome reports in India) answered `400 Unknown time zone` and the chart failed. `tz` now also
takes a UTC offset like `+05:30` or `-04:00` (at most ±14:00); the dashboard sends the
browser's current offset. An IANA name still works where the server has the data. No new
library (adding `tzdata` would need a decision).
