# 0021 – Usage analytics and plan limits (B31)

- **Date:** 2026-12-16
- **Status:** Accepted (Aarti), to be reviewed by Kiran; plan numbers and the period to be
  confirmed by the manager
- **Task:** B31 (core side; the events come from chat-service and the AI adapter, B18/B21)
- **Contract:** `docs/openapi/core.yaml` (unchanged): `POST /internal/v1/usage-events`,
  `GET /internal/v1/quota`, `GET /v1/analytics/summary`, `GET /v1/analytics/unanswered-questions`,
  `GET /v1/usage`

## Decision

1. **Plans and limits** live in `settings.USAGE_PLANS` (the manager changes the numbers
   there), per calendar month: free 500 messages, starter 5,000, pro 50,000, enterprise
   unlimited (`None`). An unknown plan gets the free limits (and a warning in the log).
2. **Only messages are blocked.** AI tokens are counted and shown (`/v1/usage`, analytics),
   never blocked: clients understand messages, not tokens. A token limit can be added later.
3. **Period: the calendar month in UTC** (1st 00:00 UTC to the next 1st, which is 05:30 in
   India). To be confirmed later; switching to "30 days from sign-up" only changes
   `usage/plans.py`.
4. **First month reduced:** a company that joins during a month gets the limit for the days
   left, rounded up: joining on 20 December (12 of 31 days) gives ceil(500 x 12 / 31) = 194.
   This matches how billing usually prorates the price, so billing can use the same rule
   later.
5. **Plan changes** (no billing yet): `python manage.py set_plan <tenant_id> <plan>`, recorded
   in the audit log (`tenant.plan_changed`). The new limit applies at once and this month's
   usage is kept: an upgrade gives more room immediately; a downgrade below what was already
   used blocks until the next month.
6. **Storage:** every event in `usage_events` (for analytics) and one counter row per tenant,
   metric and month in `usage_counters`, raised in the same transaction with an atomic
   "add n". The quota check reads one row, however many events there are. Both tables have
   Row-Level Security.
7. **Quota check:** `GET /internal/v1/quota?metric=messages` answers `limit`, `used`,
   `remaining`, the period and `allowed` (`used < limit`, or unlimited). The caller
   (chat-service, B21) answers `429 quota_exceeded` when `allowed` is false.
8. **Privacy:** unanswered questions arrive masked; core scans them again (`protect()`) and
   all other event metadata passes the same check as audit metadata (B17). Equal questions
   are grouped ignoring case and extra spaces.
9. **Clock:** an event dated in the future counts as now (like audit events).

## Known limitations

- **Double counting on retries:** events have no ID, so if a service sends the same call
  twice (after a network error), its events count twice. Rare (a message or two a month);
  the fix is an optional event ID in the contract (a PR for Kiran) when needed.
- No billing or payments: prices, invoices and the price for a short first month are
  handled outside the system for now.
- Events are kept for now; a retention period (e.g. 13 months) is to be decided.

## Evidence

`services/core/tests/test_usage.py` (31 tests): events stored only for the token's tenant,
counters per month, wrong events refused with nothing stored, masked unanswered questions,
quota allowed below the limit and blocked at it, unlimited plans, tokens never blocked,
other tenants and earlier months not counted, the first-month reduction (20 December -> 194),
`set_plan`, correct analytics numbers for a test tenant (messages, conversations, tokens,
average response time, unanswered questions, escalations), grouping of unanswered questions,
and `/v1/usage`. The three dashboard endpoints are in the role matrix (`tests/test_roles.py`).
