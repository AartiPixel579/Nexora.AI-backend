# Nexora.AI API contract (OpenAPI)

The YAML files in this folder are the **source of truth** for every HTTP endpoint.
Code must match them: each service has a test that fails if it serves a path or method
that is not in its YAML file. drf-spectacular is only used to show Swagger UI.

| File | Service | Local base URL |
|---|---|---|
| `core.yaml` | core-service: auth, users, API keys, tenant settings, knowledge sources, tickets, knowledge candidates, audit, analytics, usage | `http://localhost:8001` |
| `chat.yaml` | chat-service: conversations, streaming answers, handoff | `http://localhost:8002` |
| `voice.yaml` | voice-service: voice messages | `http://localhost:8003` |
| `forms.yaml` | forms-service: templates, submissions, render, preview, download | `http://localhost:8004` |

Format: **OpenAPI 3.0.3** (the version drf-spectacular produces). Each file is
self-contained: the shared parts (error format, pagination, security schemes) are
copied into each file and must stay identical.

Related: Celery task contracts in [`../contracts/celery-tasks.md`](../contracts/celery-tasks.md),
Postman collection in [`../postman/`](../postman/), decisions in
[`../decisions/0003-api-contract.md`](../decisions/0003-api-contract.md).

## How to use and change the contract

- **View:** each service shows Swagger UI at `/v1/docs/`. Before that is available, import a
  YAML file into Postman or open it in any OpenAPI viewer.
- **Validate** (Docker Desktop running, from the repo root):
  ```powershell
  docker run --rm -v "${PWD}/docs/openapi:/specs" -w /specs python:3.12-slim sh -c "pip install -q --root-user-action=ignore drf-spectacular~=0.28 && python validate_specs.py"
  ```
- **Change:** every change to an endpoint is a PR that updates the YAML **in the same PR** as
  the code. The other developer reviews it. Breaking changes to an existing `/v1` endpoint
  need both developers' agreement.

---

## 1. URLs and versions
- All public endpoints start with `/v1/`. Internal endpoints start with `/internal/v1/`.
- Health check: `GET /health/` (no `/v1/`, no authentication) on every service.
- Paths use lowercase and hyphens: `/v1/knowledge-sources`.
- Actions that are not plain create/read/update/delete use a verb sub-path with `POST`:
  `/v1/knowledge-sources/{id}/approve`.

## 2. Formats
- JSON bodies, `Content-Type: application/json` (file uploads use pre-signed URLs, voice uses
  `multipart/form-data`).
- Field names in `snake_case`.
- IDs are UUIDs (string, format `uuid`).
- Times are ISO 8601 in UTC with `Z`, e.g. `2026-12-02T10:15:00Z`.
- Every response has an `X-Request-ID` header (see platform-common).

## 3. Pagination
List endpoints accept `?page=` (from 1, default 1) and `?page_size=` (default 20, max 100):
```json
{ "items": [ ... ], "page": 1, "page_size": 20, "total": 57 }
```

## 4. Errors
Every error has the same shape:
```json
{
  "error": {
    "code": "validation_error",
    "message": "Human-readable explanation.",
    "details": { "email": ["This field is required."] },
    "request_id": "3f2a9c0e-1b2c-4d5e-8f90-123456789abc"
  }
}
```
`details` is `{}` unless stated. For `validation_error` it is `{field: [messages]}`.
The error handler that produces this format lives in platform-common.

| HTTP | `code` | When |
|---|---|---|
| 400 | `validation_error` | Invalid body or query |
| 401 | `not_authenticated` | No or invalid JWT / API key / service token / conversation token |
| 403 | `permission_denied` | Authenticated, but the role or key type may not do this; also widget `Origin` not allowed |
| 404 | `not_found` | Does not exist **or belongs to another tenant** (never reveal other tenants' IDs) |
| 405 | `method_not_allowed` | The endpoint exists but not with this HTTP method |
| 409 | `conflict` | Action not allowed in the current state (e.g. approve a source that is not `pending`) |
| 415 | `unsupported_media_type` | Wrong `Content-Type` (e.g. JSON expected, or a file type that is not accepted) |
| 422 | `personal_data_detected` | Approving a knowledge candidate that still contains personal data |
| 429 | `quota_exceeded` | The tenant's plan limit is reached |
| 429 | `rate_limited` | Too many requests (if rate limiting is added) |
| 500 | `internal_error` | Unexpected error; `details` empty, use `request_id` to find it in the logs |
| 503 | `service_unavailable` | The AI provider or another of our services is not responding; `Retry-After` header when known |

## 5. Authentication

| Scheme | Header | Who uses it | Where it is accepted |
|---|---|---|---|
| `userJwt` | `Authorization: Bearer <access token>` | Dashboard users (B10) | Dashboard endpoints, per the role matrix |
| `secretApiKey` | `X-API-Key: sk_...` | A client company's own server (B11) | Knowledge sources (list, get, create, upload-url, new-version; **not** approve/reject), chat, voice, forms submissions |
| `publishableKey` | `X-Publishable-Key: pk_...` + browser `Origin` | The JS widget (B11) | `GET /v1/widget/config`, creating a conversation, and (with a conversation token) the widget's chat, voice and form calls |
| `conversationToken` | `X-Conversation-Token: <JWT>` | The JS widget, per conversation | Every widget call for one conversation (see 8) |
| `serviceToken` | `X-Service-Token: <JWT>` | Our own services (B04) | `/internal/v1/...` only |

## 6. Tenant isolation
- The tenant is **never** in a URL or body. It always comes from the authentication:
  the user's tenant, the API key's tenant, the conversation token's tenant, or the service
  token's `tenant_id`.
- A resource of another tenant answers `404 not_found`, never `403`.

## 7. Roles (dashboard users)
Roles: `owner`, `admin`, `knowledge_editor`, `agent`, `viewer`. Each operation in the YAML lists
its allowed roles in its description and in `x-roles`. `agent` is shown as "Handoff specialist"
(decision 0035).

| Endpoint group | owner | admin | knowledge_editor | agent | viewer |
|---|:-:|:-:|:-:|:-:|:-:|
| `/v1/auth/me`, `/v1/auth/logout` | ✓ | ✓ | ✓ | ✓ | ✓ |
| `/v1/users` (all) | ✓ | ✓ | – | – | – |
| `/v1/api-keys` (all) | ✓ | ✓ | – | – | – |
| `GET /v1/tenant/settings` | ✓ | ✓ | ✓ | ✓ | ✓ |
| `PATCH /v1/tenant/settings`, versions, rollback, logo upload | ✓ | ✓ | – | – | – |
| `crawl` in `PATCH /v1/tenant/settings` and in rollbacks (website reading limits, 0025) | ✓ | – | – | – | – |
| `show_sources` in `PATCH /v1/tenant/settings` (sources in the chat, 0032) | ✓ | – | – | – | – |
| `GET /v1/knowledge-sources...` | ✓ | ✓ | ✓ | – | ✓ |
| create / edit / delete / upload-url / new-version knowledge sources | ✓ | ✓ | ✓ | – | – |
| approve / reject knowledge sources | ✓ | ✓ | – | – | – |
| `GET /v1/tickets...`, `/events` | ✓ | ✓ | – | their query types, assigned to them, or without a type (0035) | ✓ |
| ticket `assign` | ✓ | ✓ | – | self only | – |
| ticket `replies`, `resolve`, `reopen` | ✓ | ✓ | – | if assigned to them | – |
| ticket `query-type` (reassign type, 0035) | ✓ | ✓ | – | specialist of its current type | – |
| `GET /v1/query-types` (0035) | ✓ | ✓ | – | ✓ | – |
| create / change / delete query types (0035) | ✓ | ✓ | – | – | – |
| `/v1/auth/me/availability`, `/v1/auth/me/heartbeat` (0035) | ✓ | – | – | ✓ | – |
| `/v1/knowledge-candidates` list, read, edit, write an answer (0037) | ✓ | ✓ | ✓ | – | – |
| approve / reject knowledge candidates (0013 update) | ✓ | ✓ | – | – | – |
| `GET /v1/audit-logs` | ✓ | ✓ | – | – | – |
| `/v1/analytics/...`, `GET /v1/usage` | ✓ | ✓ | – | – | ✓ |
| `GET /v1/analytics/unanswered-questions` (0037) | ✓ | ✓ | ✓ | – | ✓ |
| forms templates (create / edit / delete) | ✓ | ✓ | – | – | – |
| forms templates (read) | ✓ | ✓ | ✓ | ✓ | ✓ |
| chat conversations and history with sources (read, dashboard) | ✓ | – | – | ✓ | – |
| forms submissions (read, dashboard) | ✓ | ✓ | – | ✓ | ✓ |
| forms submissions preview / download (dashboard) | ✓ | ✓ | – | ✓ | – |

Only an `owner` can create, change or deactivate another `owner`; a tenant always keeps at
least one active owner (`409 conflict` otherwise).

## 8. The JS widget: publishable key, Origin, CORS and conversation token
- A publishable key has `allowed_domains` (exact hosts, e.g. `shop.example.com`). Every widget
  request must have an `Origin` header whose host is in that list; wrong or missing `Origin` →
  `403 permission_denied`.
- **CORS:** the browser first sends a preflight `OPTIONS` request, which carries no key. Widget
  paths answer preflight with permissive CORS headers (allowed methods and headers, including
  `X-Publishable-Key` and `X-Conversation-Token`). The **real** request then enforces `Origin`
  against `allowed_domains`, and its response echoes that `Origin` in
  `Access-Control-Allow-Origin`.
- Every response on a widget path, preflight included, sends `Vary: Origin` (the answer depends
  on the `Origin`, so caches must not reuse it for another site). Responses **never** send
  `Access-Control-Allow-Credentials`: the widget authenticates with headers, not cookies.
- **Conversation token:**
  1. `POST /v1/chat/conversations` (publishable key + allowed `Origin`, or secret key) returns
     `201 {conversation, conversation_token, expires_at}`.
  2. Every later widget call for that conversation sends `X-Conversation-Token`: reading the
     conversation and its messages, sending messages, handoff, voice messages, and form
     submissions of that conversation.
  3. JWT, HS256, signed with `CONVERSATION_TOKEN_SECRET` (min 32 characters, **separate** from
     `SERVICE_TOKEN_SECRET`). Claims: `typ = "conversation"`, `conversation_id`, `tenant_id`,
     `iat`, `exp`. Lifetime 24 hours.
  4. `POST /v1/chat/conversations/{id}/token` (with the current valid token) returns a fresh one.
  5. The token must be valid **and** match the conversation in the URL/body **and** the
     publishable key's tenant. Bad or expired → `401 not_authenticated`; other conversation →
     `404 not_found`.
  6. With a **secret** key no conversation token is needed: the client's own server is trusted
     for its tenant.
  7. The widget keeps the token in memory or `sessionStorage`, never in a cookie shared with the
     client's site.

## 9. Internal endpoints
- Paths start with `/internal/v1/`, only `serviceToken` is accepted, and they are marked
  `x-internal: true` in the YAML.
- The tenant comes from the service token's `tenant_id`; it is never in the URL.
- They are not meant to be reachable from outside (decided in the deployment phase).

## 10. File uploads
Files never go through our services. The client asks for a **pre-signed upload URL**, uploads
the file directly to storage (SeaweedFS locally, S3 in production) with `PUT`, then sends the
returned `object_key` to the API. Downloads also use short-lived pre-signed URLs.

## 11. Streaming answers (Server-Sent Events)
`POST /v1/chat/messages` with `Accept: text/event-stream` streams the answer as Server-Sent
Events. The events (`meta`, `token`, `sources`, `done`, `error`) are defined in `chat.yaml`.
