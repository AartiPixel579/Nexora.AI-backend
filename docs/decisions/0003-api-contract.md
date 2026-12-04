# 0003 - API contract (B06)

- **Status:** Accepted (Aarti + Kiran)
- **Date:** 2026-12-03
- **Task:** B06 - API contract + API docs for testing

## Context
Two developers build four services in parallel. Every endpoint is agreed in writing before
it is built, so each side can build against the other's API without guessing, and the whole
backend can be tested without a frontend (Swagger UI, Postman).

## Decisions

### 1. Contract-first: the YAML is the source of truth
- `docs/openapi/{core,chat,voice,forms}.yaml`, one file per service, OpenAPI **3.0.3**
  (the version drf-spectacular produces).
- drf-spectacular is used **only** to show Swagger UI at `/v1/docs/` on each service.
- Each service gets one test (B06 PR 2) that fails if the code serves a path or method that
  is not in its YAML file.
- Every endpoint change updates the YAML in the same PR as the code; the other developer
  reviews it.

### 2. One self-contained file per service
- Shared parts (error format, pagination, security schemes) are copied into every file and
  must stay identical.
- `docs/openapi/validate_specs.py` checks: valid OpenAPI 3.0.3, no duplicate keys, every
  `$ref` exists, unique `operationId`, tags, explicit `security`, internal endpoints use only
  the service token, known roles in `x-roles`, shared parts identical in all files.

### 3. Common rules
See `docs/openapi/README.md`: `/v1/` prefix (`/health/` without it), `/internal/v1/` for
service-to-service, UUIDs, UTC ISO 8601, snake_case, pagination
`{items, page, page_size, total}` (max 100), one error format
`{"error": {code, message, details, request_id}}` with a fixed list of codes
(incl. `quota_exceeded` 429 and `service_unavailable` 503).

### 4. Authentication and tenant isolation
- Dashboard JWT (`Authorization: Bearer`), secret key (`X-API-Key`), publishable key
  (`X-Publishable-Key` + allowed `Origin`), conversation token (`X-Conversation-Token`),
  service token (`X-Service-Token`, B04).
- The tenant is **never** in a URL or body; it comes from the authentication.
  Another tenant's resource answers `404`, never `403`.
- Role matrix per endpoint (owner, admin, knowledge_editor, agent, viewer), also in `x-roles`.

### 5. Widget security
- Publishable keys have `allowed_domains`; wrong or missing `Origin` -> `403`.
- CORS: preflight (`OPTIONS`, no key) gets permissive headers on widget paths; the real request
  enforces `Origin`.
- Conversation token: JWT (HS256) with its own secret `CONVERSATION_TOKEN_SECRET`
  (not the service token secret), 24 h, refreshable with the current token; kept in memory or
  `sessionStorage`, never in a shared cookie. Added to `.env.example` in B19.

### 6. Additions agreed during review (beyond the first endpoint list)
- Knowledge sources: `POST .../{id}/new-version` (back to `pending`, `version + 1`, old chunks
  searchable until the new version is `ready`); status name `ingesting`;
  `DELETE /internal/v1/knowledge-sources/{id}` after the worker removed files and chunks;
  internal GET returns `content` for learned answers; status updates carry `version`
  (updates about an old version are rejected).
- Tickets: `reason` enum (`no_good_answer`, `user_requested`, `sensitive_topic`,
  `repeated_failures`); `POST /internal/v1/tickets` returns the existing unresolved ticket of
  the conversation instead of creating a duplicate.
- Quota and usage: `limit: null` means unlimited.
- "Who did it" fields are `{id, name}` objects (`UserRef`).
- Celery task names and arguments: `docs/contracts/celery-tasks.md`.

### 7. Chat
- `POST /v1/chat/messages` streams Server-Sent Events with `Accept: text/event-stream`
  (`meta`, `token`, `sources`, `done` / `error`), otherwise returns JSON.
- While a conversation is `handed_off`, user messages are saved for the agent and the bot
  does not answer (`202`).
- Messages have `input_type` (`text` / `voice`) and `audio_id` (answer audio of voice notes).

### 8. Voice
- Providers: **Deepgram** - Nova-3 speech-to-text, Flux text-to-speech (Hindi + English),
  behind swappable adapters; other providers can be added in phase 2.
- `POST /v1/voice/messages`: multipart upload, max 10 MB / 2 minutes; one JSON response
  (not streamed); if text-to-speech fails, the text answer is still returned.
- voice-service sends the transcript through chat with
  `POST /internal/v1/conversations/{id}/messages` (same steps as chat, JSON).
- Storage: the user's audio is deleted right after speech-to-text; transcript and answer are
  normal (masked) chat messages; answer audio is kept 24 hours. The widget replays the user's
  own voice note from browser memory.

### 9. Forms
- Templates with typed fields (`aadhaar` and `pan` always sensitive), versioned; deleting
  archives.
- Filling happens through chat with internal endpoints; sensitive values go only to the token
  vault (B27); chat sees tokens / masked values.
- Render (async) -> preview -> confirm -> download (B28); download before confirm -> `409`.

### 10. Error handler, Swagger UI and contract tests (B06 part 2)
- `platform_common.errors` produces the error format for DRF views, unknown URLs (404) and
  crashes (500); unexpected errors never show internal details. Without a login method DRF
  would answer 403 for "not logged in"; the handler always uses `401 not_authenticated`.
- Two codes added to `ErrorBody.code`: `method_not_allowed` (405) and
  `unsupported_media_type` (415), because DRF returns them.
- Each service serves the schema **generated from its code** (drf-spectacular) at
  `/v1/schema/` and Swagger UI at `/v1/docs/`, only when `API_DOCS_ENABLED=true`
  (true in `.env.example`, off in production). Swagger UI loads its JS/CSS from a CDN.
- `tests/test_contract.py` in every service: every endpoint in the code must be in that
  service's contract file (path + method), and the error codes must match. docker-compose
  mounts `docs/openapi` read-only at `/contracts` for this (locally and in CI).

### 11. Follow-ups agreed after B06 review
- `KnowledgeSource.active_version`: the version the chatbot answers from; `null` until the
  first version is ready; the old version stays active while a new one is pending/ingesting.
- `platform_common.pagination.PagePagination` implements section 3 of the README: invalid
  `page` / `page_size` -> `400 validation_error`; a page after the last one -> empty `items`.
- CORS on widget paths: always `Vary: Origin`, never `Access-Control-Allow-Credentials`.

### 12. Crawl limits per client (for B14)
- Tenant settings get `crawl: {max_pages, max_depth}`: defaults 200 pages and depth 10,
  platform maximum 1000 pages and depth 20 (may later depend on the plan). Owner and admin
  change them like any other setting (versioned, can be rolled back).
- `InternalKnowledgeSource.crawl` gives the worker the tenant's current limits with the
  source, so the worker never reads tenant settings itself. Per-source overrides may come later.
- The other crawl limits (same host only, 5 MB per page, 20 s per page, 10 min per crawl,
  `robots.txt`, 1 request per second per site) are worker settings in `.env`, not per client.

## Open questions / follow-ups
- **API docs path behind one gateway:** every service serves `/v1/docs/` and `/v1/schema/`.
  Locally each service has its own port; for production (deploy tasks) decide per-service
  paths or keep the docs off there.
- **Conversation retention** (how long chat text is kept, delete on request): to be decided.
- **HTTP client library** for service-to-service calls and providers (e.g. httpx) and the
  **S3 library** (e.g. boto3): to be confirmed.
- **Deepgram** data-retention / no-training settings: check in B30.
