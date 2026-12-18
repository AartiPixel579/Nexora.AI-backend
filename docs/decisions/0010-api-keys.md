# 0010 - API keys for client companies (B11)

Status: accepted
Date: 2026-12-07

## Context
Client companies call our API without a dashboard login: their own server (server to
server) and the chatbot widget on their website (in the visitor's browser). The contract
(`docs/openapi/core.yaml`) defines two key types and the endpoints to manage them.

## Decision
1. **Two key types:** `sk_` secret keys (header `X-API-Key`, server to server, never in a
   browser) and `pk_` publishable keys (header `X-Publishable-Key`, for the widget). Both
   are the prefix + 40 random letters/digits (`secrets`, ~238 bits).
2. **Stored hashed, shown once:** only the SHA-256 hash and the last 4 characters are
   stored. SHA-256 is enough because the keys are random and long (slow hashing is only
   needed for things people choose, like passwords). The full key is only in the response
   of create and rotate.
3. **Finding the tenant:** `api_keys` has Row-Level Security like every tenant table. A
   request with a key has no tenant yet, so `api_key_directory` (hash -> tenant, key id; no
   RLS, no secret) is read first, the tenant is set, and the key is loaded under RLS. This
   is the second documented exception next to `user_directory` (decision 0005).
4. **Refused:** unknown, malformed, revoked or wrong-type keys, and keys of a suspended
   company -> `401`. A publishable key whose browser `Origin` host is not in its
   `allowed_domains` (or with no `Origin`) -> `403`. No allowed domains = refused everywhere.
5. **`allowed_domains`:** exact host names only (`shop.example.com`, `localhost`), compared
   case-insensitively with the `Origin` host; the port is ignored; no wildcards, schemes or
   paths; at most 20.
6. **What a key may do:** only what the contract's `security` lists per endpoint. A secret
   key may list, read and add knowledge sources (incl. upload-url and new-version); it can
   never approve, reject, change or delete them (people only). A key has no role
   (`ApiKeyIdentity.role = None`); endpoints allow keys explicitly (`IsSecretKey`).
7. **Rotate** creates a new key with the same name, type and domains and revokes the old one
   at once (`replaced_by`). Revoked keys cannot be changed, rotated or revoked again (`409`).
8. **`last_used_at`** is written at most once per minute per key.

## Consequences
- chat, voice and forms also accept these keys (their contracts list `secretApiKey` /
  `publishableKey`), but the keys live in core's database. They need a way to ask core:
  proposed contract addition `POST /internal/v1/api-keys/verify` (service token; body: key,
  key type, origin -> tenant_id, api_key_id, type), plus a small client in platform-common.
  Built after the contract change (Kiran).
  **Update (2026-12-17, Aarti):** `POST /internal/v1/api-keys/verify` now exists in core.yaml and
  core. It runs the same checks as core's own key logins (`api_keys.authentication.check_key`,
  one implementation): 401 for unknown, malformed or revoked keys, the other type or an inactive
  company; 403 for a publishable key from a website outside `allowed_domains`. Callers do not
  cache the answer, so a revoked key is refused at once everywhere. The platform-common client
  is still to come.  
- B12's `GET /v1/widget/config` uses `PublishableKeyAuthentication` + `IsPublishableKey`.

- **Update (2026-12-18, Aarti): our own chat page.** The hosted chat link and the website bubble
  run on our widget app, so the browser's Origin is the widget's host, not the company's
  website. Companies had to add our host to every publishable key, which they did not
  understand. Now core accepts the host names in `CHAT_PAGE_HOSTS` (setting) for every
  publishable key, on top of `allowed_domains`; every other check still runs. Where the bubble
  may appear stays limited to the company's websites: `GET /v1/widget/config` now also returns
  the key's `allowed_domains`, and the chat page sends
  `Content-Security-Policy: frame-ancestors` with exactly those websites when it is opened
  inside the bubble (`?embed=1`), and `frame-ancestors 'none'` for the plain chat link.
