# Security tests (B33)

- **Part 1** (this): 97 tests on core-service, tenant isolation, roles, keys, data leaks and
  database roles.
- **Part 2** (after B27, the token vault): the vault's own attacks; closes B33.

Attack-style tests: each one tries something an attacker would, and passes only if the
attack **fails**. They live in `services/core/tests/security/`, carry the `security`
marker and run in CI with every other test.

    docker compose exec core pytest -q -m security        # only the security tests
    docker compose exec core pytest -q                    # everything (CI)

They build on B29's `tests/test_access_checks.py` (every URL: login, role, internal
tokens, another company's `{id}` -> 404) and B10's `tests/test_roles.py` (the role matrix).

## What is covered

| File | Attacks that must fail |
|---|---|
| `test_tenant_attacks.py` | Another company hidden in the **body** (ticket assignee, upload `object_key`, logo key, `tenant_id` sent by a service) or in a **token**: changed `tenant_id`, `alg: none`, expired, wrong issuer, refresh used as access (and back), broken `Authorization` headers; service tokens for another tenant (also a forged fast-first `partially_ready` progress report on another company's source), another target service, signed with another secret, or a user token in the service header. |
| `test_role_attacks.py` | Raising your own role; admins creating, demoting or deactivating owners; demoting the last owner; deactivating yourself; extra fields like `is_superuser` (there is no such field at all); a **deactivated user's still-valid token**, refresh token and logins of a **suspended company**; logged-out refresh tokens; logging out someone else; agents taking, assigning or acting on other people's tickets; assigning a ticket to a viewer. |
| `test_key_attacks.py` | `pk_` used as `sk_` and the other way round; publishable keys reading knowledge; secret keys on people-only endpoints (users, keys, audit log, tickets, settings, approvals); a copied publishable key on another website (no Origin, other site, prefix/path/glued tricks, `null`); revoked, rotated-away and suspended-company keys; guessed, empty, huge, SQL, null-byte and one-character-off keys; the full key shown again or stored in the database. |
| `test_database_role_attacks.py` | The chat-service database role (`nexora_chat_reader`, B20) reading any core table (users, password hashes, API keys, tickets, audit log, ...), writing the active-versions view, creating tables, or having superuser / bypass-RLS / create-role rights; the app role skipping Row-Level Security. |
| `test_data_leaks.py` | A whole support story full of a phone number and an email (ticket, AI summary, replies, resolve note, reopen reason, learned answer, reviewer note, another service's audit event): the raw values must be in **no table** and **no log line**; masked copies are kept. Passwords and hashes never in responses; a wrong password is not echoed or logged; tokens and keys are not logged; another company's ticket and an unknown ticket give the same 404. |

## Found and fixed by these tests

Both were fixed in their own PR first (#88), because they were live bugs.

1. The AI summary and suggested reply from chat-service (`PUT /internal/v1/tickets/{id}/suggestion`)
   were stored as sent. They are written from the end user's messages, so they can hold
   personal data. Now they pass `safe_text()` (B17) like agent replies.
2. With `LOG_LEVEL=DEBUG` the privacy scanner (Presidio) logged the raw text it scanned
   ("Context list is: ..."). The `presidio-analyzer` logger is now fixed at WARNING in
   core's settings. **Other services** need the same line (suggested to Kiran, or once in
   platform-common for all services).

## Not covered yet

- **Token vault (B27, Kiran):** tokens of form data must not be readable by another tenant,
  expire, and never reach the AI model. Added in B33 part 2, after B27.
- **Chat, forms and voice services:** their own endpoints are tested when they exist (the
  same patterns: tenant from the token, `test_access_checks.py`-style walk).
- **No limit on login attempts or API-key guesses** (no rate limiting / lockout yet).
  Not a test gap but a missing feature: needs a decision (where: app or entry point D03;
  how many attempts; lockout or slow-down). Suggested as a separate task.
