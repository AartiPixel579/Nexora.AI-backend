# 0014 - Audit log and access checks (B29, privacy layer 5)

Status: accepted
Date: 2026-12-09

## Context
Client companies (and we) must be able to answer "who did what, when, from where":
logins, data access, setting changes, approvals, deletions and refused attempts. Every
endpoint must check tenant + role before giving data, and that must stay true as new
endpoints are added. API: `docs/openapi/core.yaml` (Audit, `/internal/v1/audit-events`).

## Decision
1. **One tenant table `audit_events`** with Row-Level Security, **append-only**: a database
   trigger refuses every UPDATE and DELETE, even from our own app. Fields as in the
   contract (`action` = `resource.verb`, actor, target, occurred_at, request_id, metadata)
   plus `source` (which service reported it; shown as `metadata.source`).
2. **Core records its own events in the action's transaction** (`audit.record.record`):
   if the action is rolled back, so is its event, so the log never claims something that
   did not happen.
3. **Refused attempts survive the rollback:** `auth.login_failed` and `access.denied`
   (every 403 for a logged-in caller) are kept on the request and saved by
   `audit.middleware.AuditMiddleware` after the response, in their own transaction.
   An unknown email has no company, so it is only logged, not audited. 404s are not
   audited (another tenant's data is "not found" on purpose; noise).
4. **What core records:**
   - auth: registered, login, login_failed, refresh_reused (stolen token), logout
   - user: created, updated (role change), deactivated
   - api_key: created, updated, rotated, revoked
   - tenant_settings: updated, rolled_back
   - knowledge_source: created, updated, new_version, approved, rejected, deleted
   - knowledge_candidate: updated, approved, rejected
   - ticket: created (chat-service), viewed, assigned, unassigned, replied, resolved, reopened
   - audit_log: viewed
   - access: denied
   Data access = **sensitive reads only**: opening a ticket (details or history: an end
   user's conversation) and viewing the audit log. Lists and normal pages are not logged.
5. **Metadata holds small facts only** (IDs, field names, roles, versions), never message
   text, emails, passwords or keys. Other services' metadata passes `protect()` (B17), is
   capped at 4 KB per event, and a time in the future is capped at "now".
6. **IP address** is stored as `metadata.ip`. `TRUSTED_PROXY_HOPS` (default 0) says how
   many proxies of ours stand in front of core; the IP is read that many entries from the
   END of `X-Forwarded-For` (entries further left can be faked). 0 = the direct peer.
7. **Access checks are tested on every endpoint the code exposes** (`tests/test_access_checks.py`):
   only a named public list is open; every endpoint is public, key-only, internal or in
   the role matrix (`tests/test_roles.py`); internal endpoints need a service token with
   a tenant; every `{id}` endpoint answers 404 for another company's object and changes
   nothing. A new endpoint without these checks fails CI.

## Consequences
- Chat, forms and voice (Kiran) report their events with
  `POST /internal/v1/audit-events` (max 100 per call). A small sender helper in
  platform-common is suggested as a separate PR.
- Production: set `TRUSTED_PROXY_HOPS` to the number of our proxies once the entry point
  is decided (D03), and only if core cannot be reached directly from outside.
- Retention (how long events are kept) is not decided yet; the table only grows.
- B33 (security tests) builds on these checks.
