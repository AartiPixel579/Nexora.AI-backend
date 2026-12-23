# 0023 - Checking dashboard logins outside core

- **Status:** Accepted (Kiran + Aarti, 2026-12-16)
- **Date:** 2026-12-16
- **Applies to:** every service with dashboard endpoints besides core: forms (B26, B28), later
  chat and voice; platform-common
- **Builds on:** 0016 (login and roles), 0002 (platform-common), 0005 (RLS)

## Context
Dashboard users log in at core-service (0016) and get a 15-minute access token. Other
services also have dashboard endpoints (e.g. forms: templates for F08, submissions), and
their contracts list `userJwt`. 0016 left open how they check it: "verify the same token with
the same secret, or ask core". Asking core on every request costs a call per request and
makes every service depend on core being up; checking locally means a role change or a
deactivation is not seen at once.

## Decision
1. **Checked locally, one implementation:** `platform_common.user_token` checks core's access
   token in every service: HS256 only (never the algorithm named in the token), signed with
   `JWT_SECRET_KEY`, `typ=access`, `iss=nexora-core`, all claims of 0016 present (`sub`,
   `tenant_id`, `role`, `iat`, `exp`, `jti`), known role, at most 1 hour between `iat` and
   `exp`, 10 seconds leeway. `UserTokenAuthentication` sets the token's tenant for
   Row-Level Security; `HasRole.of(...)` applies the contract's role matrix (`x-roles`).
   Missing or invalid token -> `401 not_authenticated`, wrong role -> `403 permission_denied`.
2. **The role comes from the token.** A role change, a deactivated user or a suspended tenant
   reaches the other services when the access token expires: **up to 15 minutes**. Accepted
   for endpoints that do not show real sensitive values (form templates, lists and masked
   views).
   A token with `"pwd_change": true` (temporary password, decision 0029) is refused with 403
   in every service until the user chose their own password.
3. **Endpoints that show real sensitive values ask core every time.** For forms: submission
   render, preview and download (B28), and every later endpoint that shows or returns real
   (unmasked) values. After the local check (point 1) the service asks core whether the user
   is still active, their current role, and whether the tenant is active; no cache, or at most
   a few seconds. A deactivated user, a role that is no longer allowed or a suspended tenant
   -> `401` / `403` as in core. This needs an internal core endpoint (contract change in
   core.yaml, Aarti), built together with B28; until it exists those endpoints are not
   built.
4. **Core uses the same check:** core moves its access-token checking (and creating) to
   `platform_common.user_token`, so there is one implementation. Core keeps reading the role
   from its database on its own requests (0016, point 6).
5. **Shared secret:** every service that checks logins has `JWT_SECRET_KEY`, so technically
   any of them could also create tokens. Only core-service issues user tokens
   (`create_access_token` exists for core and for tests). If we want services that can
   only verify, we move to RS256 later (core keeps the private key, others get the public
   key).

## Consequences
- forms-service (B26 part 1) checks dashboard logins with `UserTokenAuthentication` and
  `HasRole`; its role-matrix test reads `x-roles` from `forms.yaml`.
- All services already read the same `.env` (docker-compose `env_file`), so
  `JWT_SECRET_KEY` needs no new setting.
- B28 (Aarti) needs the internal "is this user still allowed" endpoint of point 3 first
  (contract PR to Kiran for review).
- B33 (security tests) checks: tokens from another secret, `alg: none`, refresh tokens and
  service tokens are refused everywhere; the 15-minute window of point 2 is documented, not a
  bug; point 3's endpoints refuse a deactivated user at once.
- API keys and the widget's conversation token are separate: API keys through core's
  `POST /internal/v1/api-keys/verify` (B11, Aarti), conversation tokens with chat-service
  (B19).
