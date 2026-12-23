# 0028 - Notification bell in the dashboard

- **Status:** Accepted (Aarti, 2026-12-22, "decision C"); exact permissions per role to be
  decided with the manager
- **Date:** 2026-12-23
- **Applies to:** core-service (`notifications` app), dashboard (top bar)
- **Builds on:** 0005 (RLS), 0026 (version records), 0027 (requests)

## Context
Approvers did not know that something was waiting for them, and people who added a source or
asked for a change had to keep checking the Knowledge page to see what happened.

## Decision
1. **Worked out from existing data**, not a new event system: sources, version records,
   requests (0027) and learned answers already say who did what and when.
2. **Two kinds of items:**
   - *To do* (counted until someone handles them): owner, admin - sources waiting for
     approval, requests waiting; owner, admin, knowledge editor - learned answers to review.
   - *News* about your own things (counted until you mark them as read): your version
     approved, rejected (with the reason), ready or failed; your request approved or rejected
     (with the reason). Last 30 days. What you decided yourself is no news to you.
3. **Only the read time is stored**: `notification_states` (one row per user, tenant_id,
   Row-Level Security). "Mark all as read" sets it; things to do stay.
4. `GET /v1/notifications` (count + newest 20, each with a ready text and the page to open)
   and `POST /v1/notifications/read`, for every logged-in user.
5. The dashboard asks every minute (no push connection yet).

## Consequences
- Agents get handoff notifications later (tickets), as decided.
- If items grow (more kinds, more tenants), a stored event table can replace the computed
  list without changing the API.
