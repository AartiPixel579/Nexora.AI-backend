# 0024 - Token vault for sensitive form values (B27)

- **Status:** Proposed (Kiran); for review by Aarti
- **Date:** 2026-12-16
- **Applies to:** forms-service (B27 vault, B26 part 2 answers, B28 render); chat-service
  (B21: how answers reach forms); deployment (secret handling)
- **Builds on:** 0003 point 9 (forms), 0005 (RLS), 0009 (privacy layers; layer 4 = token
  vault), 0023 point 3 (real values only behind a live check at core)

## Context
Forms collect values like Aadhaar and PAN numbers in a chat. forms.yaml says: "Sensitive
values are stored only in the token vault (B27): the API, chat and logs only ever see a
token or a masked value; the real value is used only inside forms-service when the
document is rendered (B28)." 0009 left layer 4 (the vault) open. We need to decide where the
values live, how they are protected, who may ever read them back, and when they are
deleted.

## Decision
1. **What goes into the vault:** the answer to every field with `sensitive = true` (always
   for `aadhaar` and `pan`, 0023/forms.yaml), and nothing else. Non-sensitive answers stay in
   the submission as before.
2. **Where:** a table `vault_entries` in the `forms` schema, with Row-Level Security
   (0005): `id`, `tenant_id`, `token`, `submission_id`, `field_key`, `ciphertext`, `nonce`,
   `key_version`, `masked`, `created_at`, `expires_at`. The submission stores only the
   **token** (`vt_` + 22 random URL-safe characters, not derived from the value) and the
   **masked value**.
3. **Encryption:** AES-256-GCM (authenticated encryption) with a fresh random 12-byte nonce
   per value.
   - **One key per tenant**, derived with HKDF-SHA256 from a master key and the tenant id. A
     leaked tenant key never opens another tenant's values; deleting a tenant needs no key
     work (its rows go).
   - **Bound to its row:** the additional authenticated data is
     `tenant_id | submission_id | field_key | token`. A ciphertext copied to another row,
     submission or tenant does not decrypt.
   - **Master key:** a new secret `VAULT_MASTER_KEY` (32 random bytes, base64), used for
     nothing else. `key_version` on each row plus `VAULT_OLD_MASTER_KEYS` allow rotation:
     new values use the current key, old ones are read with their version and re-encrypted
     by a command.
4. **Masking (what everyone else sees),** following 0009: numbers keep their last 4
   characters (`aadhaar`: `XXXX XXXX 5246`; `pan`: `XXXXXX234F`; phone: `XXXXXX3210`); other
   sensitive text is masked fully (`[hidden]`). The masked value is made once, when stored.
5. **Who can read a real value:** only forms-service code, through one function
   (`vault.reveal()`), called **only** by the B28 render, which runs after 0023 point 3's live
   check at core. No endpoint returns a real value; the dashboard, the widget, chat-service
   and the AI model only ever get the token or the masked value. Every reveal is logged (who,
   which submission, how many values; never the values) and recorded as an audit event.
6. **How an answer reaches the vault (chat-service, B21):** chat sends the user's raw answer
   to `POST /internal/v1/form-submissions/{id}/answers` **before** saving the message or
   sending anything to the AI model. For a sensitive field, chat stores the message with the
   masked value instead of what the user typed, and the AI model only ever sees the masked
   value. forms-service checks the answer (type, rules) on the raw value, stores it in the
   vault and returns token + masked value.
7. **Never in logs or errors:** values are never logged, put in exception messages, audit
   metadata or Sentry-like reports; the vault's objects hide them in `repr`. Validation
   messages for a sensitive field never repeat the value.
8. **Deletion (proposal; product decision for Aarti / the manager):**
   - submission confirmed and the document downloaded or rendered: values deleted after
     **30 days** (the filled document itself follows B28's rules);
   - submission never finished (`collecting`): deleted after **7 days**;
   - the submission or the tenant deleted: deleted at once;
   - a periodic purge command removes expired rows (`expires_at`). The filled PDF/DOCX is
     separate (B28) and is the only other place real values exist.
9. **Library:** `cryptography` (pyca), pinned, installed only in forms-service.
   Alternative considered: Postgres `pgcrypto` (no new Python library), rejected because the
   key would be sent inside SQL statements, where it can end up in Postgres logs and
   statistics.

## Consequences
- **Needs approval:** the new library `cryptography` (point 9), and the retention times of
  point 8.
- `.env.example` gets `VAULT_MASTER_KEY=` (empty; how to create one in the README) and
  `VAULT_OLD_MASTER_KEYS=` (shared-file PR). Locally every container reads the same `.env`
  (docker-compose `env_file`), so other containers technically see the key on a laptop; in
  production only forms-service gets `VAULT_MASTER_KEY` from the secret store.
- forms-service refuses to start without a valid `VAULT_MASTER_KEY` (32 bytes).
- B26 part 2 (answers) and B28 (render) use the vault; B21 follows point 6.
- B33 part 2 tests the vault: another tenant's token or ciphertext does not decrypt, moved
  rows do not decrypt, no endpoint or log contains a real value, expired rows are purged,
  a reveal without the live check is refused.
- Losing `VAULT_MASTER_KEY` makes all stored values unreadable (by design); the key must be
  backed up in the secret store, separately from database backups.
