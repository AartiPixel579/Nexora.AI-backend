# 0011 - Tenant settings, versions and the widget config (B12)

Status: accepted
Date: 2026-12-07

## Context
Every client company sets up its chatbot: name, logo, colours, chatbot name, welcome
message, languages, enabled features and crawl limits. Changes must be reversible, and
other services (chat, voice, forms, the ingestion worker) read the settings often.
API: `docs/openapi/core.yaml` (Tenant settings, Widget, Internal: settings).

## Decision
1. **Every version is kept** in `tenant_settings_versions` (tenant + Row-Level Security):
   one row per version with the full snapshot (JSON), who, when, change note and
   `restored_from`. The current settings are the highest version. Nothing is updated or
   deleted.
2. **Version 1 with defaults** is created at registration (and, for companies that have
   none yet, on first read): display name = company name, chatbot "Assistant",
   "Hi! How can I help you today?", languages `["en"]`, an indigo colour set, all features
   off (each is switched on by its own task), crawl 200 pages / depth 10.
3. **Changes** (`PATCH`) need `expected_version` = the current version, else `409`; the
   tenant row is locked, so two saves at the same moment are handled one after the other.
   Objects (`colors`, `enabled_features`, `crawl`) are replaced as a whole;
   `default_language` must be one of `languages`. **Rollback** adds a new version that
   copies an old one (`restored_from`); history is never rewritten.
4. **Logo:** pre-signed `PUT` upload like documents (decision 0008), PNG / JPEG / SVG, max
   2 MB, at `tenants/{tenant_id}/branding/logo-{id}.{ext}`; checked (own tenant, type, size,
   first bytes) before it is saved. SVGs with scripts, event handlers, `javascript:` or
   `foreignObject` are refused, and SVG download links force a download. `logo_url` is a
   1-hour link. Old logos are kept (rollback needs them).
5. **Other services** read `GET /internal/v1/tenant/settings` with a service token (any of
   our services, for the token's tenant). The answer is cached in Redis (db 1) for 5
   minutes; every change and rollback clears the tenant's entry after commit, so callers
   never get settings older than the last change. If Redis is down, the database answers.
6. **Widget:** `GET /v1/widget/config` = the public subset, for a publishable key from an
   allowed website (B11).
7. The ingestion worker's crawl limits (`crawl` in the internal knowledge-source answer,
   decision 0008) now come from these settings.

## Consequences
- core-service uses Django's Redis cache (`REDIS_CACHE_URL`, already in `.env`).
- Later: per-plan limits for crawl settings (B31), more features as they are built.

## Update 2026-12-22: "use this version" makes it live, no new version (Aarti)
- A **live marker** (`tenant_settings_versions.is_live`, at most one per tenant) says which
  version the dashboard, chat and widget use. Tenants without a marked row use the newest
  version, as before (no data migration needed).
- `POST /v1/tenant/settings/versions/{version}/rollback` only moves the marker: no version is
  added or deleted, and any version (older or newer) can be made live again. It answers 200.
- A change is built from the live version, numbered after the newest, and becomes live;
  `expected_version` is compared with the live version.
- The version's `crawl` limits come back with it, also for an admin (this replaces 0025's
  "an admin's rollback keeps the crawl limits"); who may switch will be decided with the
  manager.
