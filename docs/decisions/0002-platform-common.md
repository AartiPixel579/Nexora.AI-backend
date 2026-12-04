# 0002 - Shared package platform-common (B04)

- **Status:** Accepted (Aarti + Kiran)
- **Date:** 2026-12-02
- **Task:** B04 - Shared package: platform-common

## Context
All services (core, chat, voice, forms, ingestion-worker) need the same basics:
know the current tenant, pass a request ID through every call and log line, and call
each other securely. `packages/platform_common` is a small Python package every
service installs.

## Decisions

### 1. Package
- Name `platform-common`, import name `platform_common`, version 0.1.0, Python 3.12.
- "src layout" (`src/platform_common/`), so tests use the installed package exactly as
  services do.
- Dependencies: `Django~=5.2.0`, `djangorestframework~=3.16.0`, `PyJWT~=2.15`
  (2.15.1 installed and tested; "install, then freeze").
- Services install it with `pip install ./packages/platform_common`
  (Docker build context = repo root, see 0001).

### 2. Tenant context (`tenancy/context.py`)
- Stored in a `contextvars.ContextVar`: async-safe and thread-safe, so concurrent
  requests never see each other's tenant (tested with asyncio and threads).
- The tenant ID is always a `uuid.UUID`; strings are converted, anything else is rejected.
- API: `set_current_tenant()`, `get_current_tenant()`, `reset_current_tenant()`,
  plus `require_current_tenant()` (raises if no tenant) and `tenant_context()`
  (for Celery tasks and tests).
- Who sets it: B10/B11 authentication (after checking a user JWT / API key) and
  `ServiceTokenAuthentication` (from a valid service token). It is **never** taken
  from a plain request header.

### 3. Request ID (`request_id.py`)
- Header `X-Request-ID`. A caller's value is kept only if it is safe
  (letters, digits, `- _ . :`, max 128 characters); otherwise a new UUID is created.
  This prevents log injection.
- Returned in the response header and available as `request.request_id`.

### 4. Service-to-service tokens (`tenancy/service_token.py`)
- JWT, **HS256**, signed with `SERVICE_TOKEN_SECRET` (min 32 characters, shared by all services).
- Claims: `iss` = calling service (`SERVICE_NAME`), `aud` = target service, `iat`,
  `exp` (60 s by default, max 300 s), `jti` (unique ID), optional `tenant_id` (UUID).
- 10 seconds leeway for clock differences.
- Header **`X-Service-Token`** (not `Authorization`, which B10 uses for user JWTs).
- Only HS256 is accepted (blocks `alg: none`); all claims are required; tokens that
  live longer than 300 s are rejected.
- `ServiceTokenAuthentication` (DRF): no header → lets other auth classes try;
  bad token → 401; good token → `request.user` is a `ServiceIdentity` and the token's
  tenant becomes the current tenant.
- `internal_headers(target_service)` builds the headers for calling another service
  (token with the current tenant + current request ID).

### 5. Middleware (`middleware.py`)
- `RequestContextMiddleware`, near the top of every service's `MIDDLEWARE`.
- Sets the request ID at the start; **always** clears request ID and tenant at the end,
  even if the view fails (threads are reused). Supports sync and async views.
- Streaming responses (B21, Server-Sent Events) produce their body after the middleware
  has finished: the view must capture the tenant and wrap its generator in
  `tenant_context()`.

### 6. Logging (`log_context.py`)
- `RequestContextLogFilter` adds `request_id` and `tenant_id` ("-" if not set) to every
  log record; `LOG_FORMAT` shows both.

### 7. Folder ownership inside `platform_common/`
| Path | Owner | Task |
|---|---|---|
| `tenancy/context.py` (ContextVar, set/get/reset_current_tenant) | Kiran | B04 |
| `tenancy/service_token.py` (service tokens) | Kiran | B04 |
| `tenancy/db.py` (`SET LOCAL app.tenant_id` helper, reads `get_current_tenant()`) | Aarti | B09 |
| `request_id.py`, `middleware.py`, `headers.py`, `log_context.py` | Kiran | B04 |
| `errors.py` (error format: DRF exception handler, JSON 404/500) | Kiran | B06 |
| `pagination.py` (`{items, page, page_size, total}`) | Kiran | B06 |
| `privacy/` (privacy layers 1-3) | Aarti | B17 |

Changes to any file in `platform_common` go through a PR reviewed by the other developer.

## Consequences / follow-ups
- **B03 (template):** install the package, set `SERVICE_NAME` and `SERVICE_TOKEN_SECRET`
  from `.env`, add the middleware and the log filter (see the package README).
- **B09:** `tenancy/db.py` uses `require_current_tenant()` for `SET LOCAL app.tenant_id`.
- **B10/B11:** call `set_current_tenant()` after a successful login / API-key check.
- **B12 and other internal endpoints:** use `ServiceTokenAuthentication`; callers use
  `internal_headers()`.
- **B21:** streaming responses must wrap their generator in `tenant_context()`.