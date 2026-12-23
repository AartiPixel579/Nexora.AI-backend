# 0029 - Passwords and accounts: password rules, temporary passwords, forgot password, profile, reactivate

- **Status:** Accepted (Aarti, 2026-12-23); roles per action may be refined with the manager
- **Date:** 2026-12-23
- **Applies to:** core-service (accounts), dashboard (login, team, profile)
- **Builds on:** 0016 (login and roles), 0014 (audit log), 0005 (RLS)

## Context
Owners and admins create teammates with a password, but nobody could reset a password, a
forgotten password had no way back, nobody could change their own name or password, a
deactivated teammate could not be reactivated, and weak passwords like `abcd1234` were
accepted.

## Decision
1. **Password rules** (every new password: sign-up, new teammate, resets, changes): at least
   8 characters with an uppercase letter, a lowercase letter, a number and a symbol, plus
   Django's existing checks (not common, not only digits, not like the email or name).
   Existing passwords keep working until they are changed. The dashboard shows the rules as a
   live checklist.
2. **Temporary passwords:** a password chosen by an owner/admin (new teammate, reset) sets
   `users.must_change_password`. Until the person chose their own, core answers 403 on every
   endpoint except `GET /v1/auth/me`, `POST /v1/auth/change-password` and logout; the dashboard
   shows only "Choose a new password".
3. **Change password** (`POST /v1/auth/change-password`): needs the current password; logs out
   every other login and returns new tokens for this one.
4. **Profile** (`PATCH /v1/auth/me`): your own name. Changing the email needs a confirmation
   email to the new address: later.
5. **Owner/admin on the Team page:** `POST /v1/users/{id}/reset-password` (temporary password,
   logged out everywhere) and `POST /v1/users/{id}/reactivate` (same role as before). Only an
   owner may do either for an owner; your own password only through change-password.
6. **Forgot password** (`POST /v1/auth/forgot-password`, `POST /v1/auth/reset-password`):
   - always the same `202` answer, so nobody can find out which emails have an account;
   - only active users of active companies get an email; the link (Django's password reset
     token) works once and for 1 hour (`PASSWORD_RESET_TIMEOUT`), and resetting logs out
     everywhere;
   - at most 3 emails per address and 10 requests per IP address per hour (Redis cache);
   - the email is sent after the transaction commits; a mail server error is logged and never
     changes the answer.
7. **Email sending:** Django's built-in mail, no new library. `EMAIL_HOST` empty = printed in
   the logs (laptops, CI). Demo: Gmail SMTP with an app password, set on Railway core only.
   Settings in `.env.example`: `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`,
   `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`, `DASHBOARD_URL`.
8. **Audit:** `auth.password_changed`, `auth.password_reset_requested`, `auth.password_reset`,
   `user.password_reset`, `user.reactivated`, `user.updated` (own name).

## Consequences
- The forced change is enforced in **every service** (update 2026-12-23, below).
- Gmail limits how many emails a day it sends; a real email service (e.g. AWS SES, with the
  AWS deploy) replaces it before production by changing only the settings.
- The forgot-password endpoints are public, so they are listed in `tests/test_access_checks.py`
  with the reason.

## Update 2026-12-23 - the forced change in forms and chat (Kiran + Aarti)
Forms and chat check the dashboard login themselves (0023) and did not know
`must_change_password`: a user with a temporary password could call them directly (e.g. an
admin resets an agent's password and reads the chat history, which admins may not see).
1. While `must_change_password` is true, the access token carries the claim
   `"pwd_change": true`; normal tokens have no such claim. All access tokens come from core's
   `issue_access_token(user)` (also on refresh, with the user read fresh from the database),
   so the token issued after change-password has no claim, and after an admin reset (all
   refresh tokens revoked) the next login gets it.
2. platform-common's `UserTokenAuthentication` refuses a token with the claim: `403
   permission_denied` "Choose your own password first." (core's text) on every endpoint of
   forms and chat (and any later service). A claim that is not `true`/`false` makes the token
   invalid (401).
3. core keeps its database check (`HasRole`); the claim is for the other services.
4. Access tokens issued before a reset stay valid in forms and chat until they expire (at most
   15 minutes, 0023 point 2); refresh tokens are revoked at once.
