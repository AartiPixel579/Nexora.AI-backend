# 0016 – Login and roles for dashboard users (B10)

- **Date:** 2026-12-07
- **Status:** Accepted (Aarti, reviewed by Kiran)
- **Task:** B10
- **Renumbered:** 2026-12-16, was 0007 (that number is also used by `0007-document-extraction.md`); content unchanged

## Decision

1. **Own token code with PyJWT** (already installed through platform-common), not the
   SimpleJWT library: its token tables have no `tenant_id`, which would break the rule that
   every tenant table has Row-Level Security (0005).
2. **Access token:** JWT, HS256, **15 minutes**, sent as `Authorization: Bearer <token>`.
   Claims: `typ=access`, `sub` (user id), `tenant_id`, `role`, `iat`, `exp`, `jti`, `iss=nexora-core`.
3. **Refresh token:** JWT, **7 days**, only for `/v1/auth/refresh` and `/v1/auth/logout`.
   Every refresh token is a row in `refresh_tokens` (tenant-owned, RLS), so it can be revoked.
4. **Own secret `JWT_SECRET_KEY`** (≥ 32 characters), used for nothing else
   (not `SERVICE_TOKEN_SECRET`, not `CONVERSATION_TOKEN_SECRET`).
5. **Rotation with reuse detection:** each refresh returns a new refresh token and revokes the
   old one. Using a revoked one again revokes every token of that login ("family"); other
   logins of the same user keep working.
6. **On every request** the access token's tenant is set for RLS, then the user is loaded under
   RLS. The **role is read from the database**, so role changes and deactivations take effect
   at once. A suspended company or an inactive user → `401`.
7. **Roles per endpoint** come from the contract's role matrix (`x-roles` in
   `docs/openapi/core.yaml`); `HasRole.of(...)` enforces them; a test reads the matrix from the
   contract and calls every endpoint with every role.
8. **Login errors** are the same for unknown email, wrong password, inactive user and suspended
   company ("Invalid email or password."), and an unknown email still runs a password check, so
   neither the message nor the timing tells which emails exist.
9. **Password rules:** at least 8 characters, not a common password, not only digits, not too
   similar to the email or name (Django's validators).
10. **User rules:** only an owner can create, change or deactivate an owner (or give the owner
   role); nobody can deactivate themselves; the last active owner cannot be demoted (`409`).
   Deactivation keeps the row (audit) and revokes all the user's refresh tokens.

## Not in B10 (later)

- **Rate limiting** of login / refresh (password guessing): B33 security tests + deployment.
- **Password reset by email** and invitations: there is no email service yet.
- **API keys** for client companies: B11.

## Consequences

- Login flow: `user_directory` (email → tenant) → set tenant → load user under RLS → check password.
- Other services do not check user JWTs yet; when they need to, they verify the same token
  with the same secret, or ask core-service.
