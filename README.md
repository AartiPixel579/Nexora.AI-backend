# Nexora.AI — Backend

Backend for a multi-tenant AI chatbot SaaS platform.

## Services
| Service | Folder | Local port |
|---|---|---|
| core-service | services/core | 8001 |
| chat-service | services/chat | 8002 |
| voice-service | services/voice | 8003 |
| form-service | services/forms | 8004 |
| ingestion-worker | services/ingestion_worker | – |
| platform-common (shared code) | packages/platform_common | – |

## How we work
- `main` is protected: every change goes through a pull request with 1 approval.
- Branch names: `feat/<TaskID>-short-name` (example: `feat/B10-login-roles`)
- Commit messages: `feat:`, `fix:`, `chore:`, `test:`, `docs:`
- One GitHub issue per task. Never commit secrets or `.env` files.


## Project board
All tasks are tracked as GitHub issues (one per task ID) on the **Nexora.AI Backend** board in the repo's **Projects** tab.

## Local development

One command starts the shared infrastructure: PostgreSQL + pgvector, Redis and
SeaweedFS (S3-compatible file storage). App services are added in B03.
Decisions and reasons: [docs/decisions/0001-local-environment.md](docs/decisions/0001-local-environment.md).

### Prerequisites
- Docker Desktop (on Windows: with WSL2), running ("Engine running")
- Git

### First-time setup
```powershell
git clone https://github.com/AartiPixel579/Nexora.AI-backend.git
cd Nexora.AI-backend
copy .env.example .env        # macOS/Linux: cp .env.example .env
# forms-service needs a vault key (B27): create one and put it into your .env (not shown)
$b = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
(Get-Content .env) -replace '^VAULT_MASTER_KEY=.*', "VAULT_MASTER_KEY=$([Convert]::ToBase64String($b))" | Set-Content .env
docker compose up -d
docker compose ps -a
```
After 30-60 seconds you should see:
- `postgres`, `redis`, `seaweedfs`: **Up (healthy)**
- `seaweedfs-init`: **Exited (0)** (one-time job that creates the bucket)

### What runs
| Service | Address from your laptop | Used for |
|---|---|---|
| PostgreSQL 17 + pgvector | `localhost:5432`, database `nexora` | Data and vector search |
| Redis 7.4 | `localhost:6379` | Celery job queue (db 0), cache (db 1) |
| SeaweedFS S3 API | `http://localhost:8333`, bucket `nexora-local` | Uploaded files |
| SeaweedFS file browser | `http://localhost:8888` | Browse stored files |

Inside Docker, services use the container names instead: `postgres:5432`, `redis:6379`,
`seaweedfs:8333`.

### Everyday commands
| Command | What it does |
|---|---|
| `docker compose up -d` | Start everything in the background |
| `docker compose ps -a` | Show status |
| `docker compose logs -f <service>` | Follow a service's logs |
| `docker compose down` | Stop and remove containers (**keeps data**) |
| `docker compose down -v` | Stop and **delete all local data** (database and files) |

### Check that it works
```powershell
# Postgres: init script ran
docker compose logs postgres | Select-String "nexora-init"
# pgvector enabled
docker compose exec postgres psql -P pager=off -U postgres -d nexora -c "\dx"
# 5 schemas owned by nexora_app
docker compose exec postgres psql -P pager=off -U postgres -d nexora -c "\dn"
# nexora_app: rolsuper, rolbypassrls, rolcreaterole must be f; rolcreatedb must be t (tests create test_nexora)
docker compose exec postgres psql -P pager=off -U postgres -d nexora -c "SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = 'nexora_app';"
# Log in as the app user: expect nexora_app | UTC | [1,2,3]
docker compose exec -e PGPASSWORD=change-me postgres psql -P pager=off -h localhost -U nexora_app -d nexora -c "SELECT current_user, current_setting('TimeZone') AS tz, '[1,2,3]'::vector AS vector_test;"
# Tests can create a database that already has pgvector + the 5 schemas (copied from template1)
docker compose exec -e PGPASSWORD=change-me postgres psql -P pager=off -h localhost -U nexora_app -d nexora -c "CREATE DATABASE test_check;"
docker compose exec -e PGPASSWORD=change-me postgres psql -P pager=off -h localhost -U nexora_app -d test_check -c "\dx" -c "\dn"
docker compose exec -e PGPASSWORD=change-me postgres psql -P pager=off -h localhost -U nexora_app -d nexora -c "DROP DATABASE test_check;"
# Read-only chat role (needs CHAT_DB_PASSWORD in .env): expect nexora_chat_reader | f | f | f | f
docker compose exec postgres psql -P pager=off -U postgres -d nexora -c "SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = 'nexora_chat_reader';"
# Redis: expect PONG
docker compose exec redis redis-cli ping
# SeaweedFS: bucket created
docker compose logs seaweedfs-init
# S3 login with the keys from .env: expect XML with nexora-local and 200
curl.exe -s -w "`n%{http_code}`n" --aws-sigv4 "aws:amz:us-east-1:s3" --user "nexora-local-key:change-me-too" http://localhost:8333/
```
(Use the passwords from your own `.env` if you changed them. In Windows PowerShell use
`curl.exe`, because `curl` is a different built-in command.)

### Troubleshooting
- **`bind: ... 127.0.0.1:5432` / port already in use:** another PostgreSQL is running on
  your laptop. Find it with `netstat -ano | findstr :5432`. If it is a Windows service, stop it
  in an Administrator PowerShell: `Stop-Service postgresql-x64-<version>` and
  `Set-Service postgresql-x64-<version> -StartupType Manual`.
- **Postgres fails with `$'\r': command not found`:** a `.sh` file has Windows line endings
  (CRLF). In VS Code click **CRLF** in the status bar, choose **LF**, save, then
  `docker compose down -v` and `docker compose up -d`.
- **Changed `01-init.sh` but nothing happened:** the init script only runs when the data
  volume is empty. Run `docker compose down -v` (deletes local data), then `docker compose up -d`.
- **Add the read-only chat role to an existing database** (no data is lost): set
  `CHAT_DB_PASSWORD` in `.env`, then
  `docker compose up -d --force-recreate postgres` (so the container sees the new value) and
  `docker compose exec postgres bash /docker-entrypoint-initdb.d/02-chat-role.sh`.
  Safe to run again: it updates the password and grants SELECT on `ingestion.chunks` and
  `core.knowledge_active_versions` if they exist (e.g. after you created the role late).
- **psql shows `(END)` and the terminal seems stuck:** that is the pager. Press `q`.
- **Tests fail with `permission denied to create database`, or the test database has no
  pgvector:** your local database was created before the test database fix (2026-11-30).
  Run `docker compose down -v` (deletes local data), then `docker compose up -d`.


  ## Services (B03)

Four Django services run from the same template. They differ only in their
environment (`docker-compose.yml`): name, port and database schema.

| Service | Folder | Address | DB schema |
|---|---|---|---|
| core-service | services/core | http://localhost:8001/health/ | core |
| chat-service | services/chat | http://localhost:8002/health/ | chat |
| voice-service | services/voice | http://localhost:8003/health/ | voice |
| forms-service | services/forms | http://localhost:8004/health/ | forms |

### Run
```powershell
docker compose up -d --build     # --build: needed the first time and after changing requirements*.txt or a Dockerfile
docker compose ps -a             # core, chat, voice, forms: Up (healthy)
```
Saving a `.py` file restarts that service automatically (no rebuild).

### Test
Tests run inside the container (it already has the settings and the database):
```powershell
docker compose exec core pytest
```
Each service uses its own test database (e.g. `test_nexora_core`), created and deleted by the tests.

### Logs
```powershell
docker compose logs -f core
```
Every line shows `service=`, `request_id=` and `tenant_id=`. A request sent with an
`X-Request-ID` header keeps that ID; otherwise a new one is created and returned in the response.
`/health/` calls are logged only when `LOG_LEVEL=DEBUG`.

### Add a new service
1. Copy `services/_template` to `services/<name>` (never edit `_template` for one service only).
2. Add a block to `docker-compose.yml` like `core`: new `SERVICE_NAME`, `DB_SCHEMA`, `PORT`, folder.
3. If it needs a new database schema, add it to `docker/postgres/init/01-init.sh`.

### Important
- Database tables: `docker compose exec core python manage.py migrate` (after pulling new migrations).
- DRF endpoints are closed by default (`IsAuthenticated`); core-service logs users in with JWT
  (B10), API keys follow in B11.

  ## Lint and CI (B05)

Every pull request to `main` runs CI automatically (`.github/workflows/ci.yml`):

| Check | What it does |
|---|---|
| `lint` | `ruff check .` (problems) and `black --check .` (formatting) on the whole repo |
| `platform-common tests` | the shared package's tests |
| `tests (core / chat / voice / forms)` | each service's tests in Docker, like `docker compose exec <service> pytest` |
| `ci-passed` | green only if all checks above are green; **a PR can only be merged when it is green** |

Lint settings: `pyproject.toml` (line length 100, Python 3.12). Tool versions: `requirements-lint.txt`.

### Run the same checks on your laptop before pushing
One-time setup (PowerShell, repo root; `.venv` is git-ignored):
```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-lint.txt
```
Before every push:
```powershell
.venv\Scripts\ruff check --fix .    # find and fix problems
.venv\Scripts\black .               # format the code
docker compose exec core pytest     # tests of the service(s) you changed
```

## Tenant isolation (B09)

Every client company only ever sees its own data, enforced by PostgreSQL **Row-Level Security**
(details: `docs/decisions/0005-tenant-isolation-rls.md`).

- Every request is one database transaction; before each query the current tenant is set in
  Postgres (`app.tenant_id`). **No tenant set → no rows.**
- New tenant-owned table: give it a `tenant_id` column and add
  `*rls_operations("<table>")` (from `platform_common.tenancy.db`) to its migration.
- Celery tasks and scripts: `with tenant_transaction(tenant_id): ...`
- Async views: `@transaction.non_atomic_requests` + database work in `tenant_transaction(...)`.
- core-service tables: `tenants`, `users` (RLS) and `user_directory` (login lookup, no RLS, no password).

## Login and roles (B10)

Dashboard users log in at core-service (details: `docs/decisions/0016-login-and-roles.md`).

| Endpoint | Who |
|---|---|
| `POST /v1/auth/register` (new company + its owner), `/login`, `/refresh` | anyone |
| `POST /v1/auth/forgot-password`, `/reset-password` (decision 0029) | anyone |
| `POST /v1/auth/logout`, `GET`/`PATCH /v1/auth/me`, `POST /v1/auth/change-password` | any logged-in user |
| `/v1/users`, `/v1/users/{id}`, `/v1/users/{id}/reset-password`, `/reactivate` | owner, admin |

- Access token: 15 minutes, `Authorization: Bearer <token>`. Refresh token: 7 days, rotated on use.
- Try it in Swagger: http://localhost:8001/v1/docs/ → `POST /v1/auth/register` → copy `access`
  → **Authorize** → paste → `GET /v1/auth/me`.
- Roles per endpoint: the contract's `x-roles` (`docs/openapi/core.yaml`); `tests/test_roles.py`
  checks every endpoint with every role.

**Passwords and accounts (decision 0029):**
- Every new password: at least 8 characters with an uppercase letter, a lowercase letter, a
  number and a symbol (plus Django's checks: not common, not only digits, not like the email or
  name).
- A password an owner/admin chose (new teammate, reset) is temporary: until the person chose
  their own (`must_change_password`), only `GET /v1/auth/me`, change-password and logout work.
- Forgot password emails a one-time link (1 hour). Locally (empty `EMAIL_HOST`) the email is
  printed in the core logs: `docker compose logs core` and open the link from there.
- Gmail for the demo: turn on 2-step verification on the Google account, create an **app
  password** (Google account, Security, App passwords) and put it in `EMAIL_HOST_PASSWORD` on
  Railway core (see `.env.example`). Never the normal password; never in git or chat.

## Knowledge sources (B13)

Clients add **websites** and **documents** (PDF, Word .docx, at most 25 MB) at core-service.
Nothing is read until an owner or admin **approves** it (details:
`docs/decisions/0008-knowledge-sources.md`).

```
add (pending) --approve--> approved --worker--> ingesting --> ready | failed
              --reject---> rejected
```

| Endpoint | Who |
|---|---|
| `GET /v1/knowledge-sources`, `GET .../{id}` | owner, admin, knowledge_editor, viewer |
| `POST /v1/knowledge-sources`, `POST .../upload-url`, `PATCH` / `DELETE .../{id}`, `POST .../{id}/new-version` | owner, admin, knowledge_editor |
| `POST .../{id}/approve`, `POST .../{id}/reject` | owner, admin |
| `/internal/v1/knowledge-sources/...` | ingestion worker only (service token) |

Upload a document: `POST .../upload-url` → `PUT` the file to `upload_url` (header
`Content-Type` = the type you announced, exactly the announced size) → `POST /v1/knowledge-sources`
with `{"type": "file", "name": ..., "object_key": ...}`.
Approving sends the Celery job `ingestion.ingest_source`; deleting sends `ingestion.delete_source`
(`docs/contracts/celery-tasks.md`).

**Deleting and restoring (decision 0034).** An approved delete makes the source `deleting`
(the chatbot stops using it at once); the worker removes its chunks but keeps the original,
then it is `deleted`. For 30 days (`KNOWLEDGE_RESTORE_DAYS`) it can be restored: a request
`{"kind": "undelete", "reason": ...}` that an owner or admin approves; it is read again as a
new version. The bell reminds 3 days before removal. Then the daily job removes it for good
(files, then the row; the audit log keeps `knowledge_source.removed`):

**Scheduled job on core** (once a day, same image and settings as core, e.g. a Railway cron
service like forms-daily; start command, cron `0 21 * * *` = 02:30 India time):
```
python manage.py remove_deleted_sources
```
`--dry-run` only prints what it would remove. Safe to run twice.

## API keys (B11)

Client companies call the API with keys instead of a dashboard login (details:
`docs/decisions/0010-api-keys.md`). Owners and admins manage them at `/v1/api-keys`.

| Key | Header | For | Rule |
|---|---|---|---|
| `sk_...` secret | `X-API-Key` | the company's own server | never in a browser |
| `pk_...` publishable | `X-Publishable-Key` | the website widget | the browser's `Origin` must be in the key's `allowed_domains` |

The full key is shown **once** (create / rotate); only its hash is stored. Revoked keys and
keys used from another website are refused. A secret key may list, read and add knowledge
sources, but never approve, change or delete them.

## Hiding unfinished features (decision 0031)

`HIDDEN_FEATURES` on **core** switches features off for every company (e.g. on the demo),
without deleting anything. Comma list of `forms`, `learned_answers`, `human_handoff`,
`agent_role`, `viewer_role`; empty (the default, also in tests) = everything shown.

| Hidden | What happens |
|---|---|
| `forms` | Dashboard hides Forms; chatbot gets `enabled_features.forms = false` |
| `learned_answers` | `/v1/knowledge-candidates` answers 404; no bell items; `learning = false` |
| `human_handoff` | `human_handoff = false`: no "talk to a person" (Conversations stays) |
| `agent_role`, `viewer_role` | That role cannot be given (400); people who have it keep it |

The dashboard reads the list from `GET /v1/auth/me` (`hidden_features`). The company's own
choices for hidden chatbot features are kept and come back when the feature is shown again.
Demo (Railway core): `HIDDEN_FEATURES=forms,learned_answers,human_handoff,agent_role,viewer_role`.

## Tenant settings (B12)

Each company's chatbot settings and branding live at `/v1/tenant/settings` (details:
`docs/decisions/0011-tenant-settings.md`). Every change is a **new version**:

- `PATCH` needs `expected_version` (the current one), else `409`, so two admins cannot
  overwrite each other.
- `GET /v1/tenant/settings/versions` shows the history; `POST .../versions/{v}/rollback`
  creates a new version that copies an old one.
- The widget reads the public part at `GET /v1/widget/config` (publishable key).
- Other services read `GET /internal/v1/tenant/settings` with a service token (cached in
  Redis, cleared on every change).
- **Languages (decision 0030):** only `en`, `hi`, `de`, `es`, `fr`. Anything else is refused;
  older settings with other codes are shown without them (English if nothing is left).


## Tickets (B22)

Conversations a human must handle (details: `docs/decisions/0012-tickets.md`):

- chat-service opens a ticket with `POST /internal/v1/tickets` (one unresolved ticket per
  conversation) and adds the AI summary / suggested reply with `PUT .../suggestion`.
- Agents work with `/v1/tickets`: list (filters `status`, `assignee_id`, `priority`),
  `assign` (agents only to themselves), `replies`, `resolve`, `reopen`, and `events` (the
  full history of every action).
- A reply is delivered to the user through chat-service. On a laptop, until chat-service
  has that endpoint, set `TICKET_REPLY_DELIVERY=log` in `.env` (already in `.env.example`).
- Texts kept in the history (replies, notes) are protected by the privacy layers (B17).


## Knowledge candidates (B25)

Agent answers offered as knowledge (details: `docs/decisions/0013-knowledge-candidates.md`):

- When an agent resolves a ticket with `offer_as_knowledge: true` and
  `case_specific: false`, a **pending** candidate is created. Its answer is the agent's
  replies; its question is a draft from the ticket's AI summary (it can be empty).
- Owners, admins and knowledge editors review them at `/v1/knowledge-candidates`
  (filter `status`). They can edit the question or answer (`PATCH`), `approve` or `reject`.
- Texts are saved after the privacy layers (B17). A candidate with personal data cannot
  be approved (`422 personal_data_detected`) until the editor removes it.
- Approve creates a `learned_answer` knowledge source (already approved) and queues the
  ingestion job. Reject creates nothing. The worker indexes learned answers from B16.


## Audit log (B29)

Who did what, when and from where (details: `docs/decisions/0014-audit-log.md`):

- Owners and admins read it at `GET /v1/audit-logs` (filters `actor_id`, `action`,
  `from`, `to`; newest first). Other services report events with
  `POST /internal/v1/audit-events`.
- Logins (also failed ones), user and API key changes, settings, knowledge approvals and
  deletions, ticket actions, opening a ticket, and every refused (403) attempt.
- The table is append-only: the database refuses UPDATE and DELETE.
- The IP address is stored. Behind our own proxies set `TRUSTED_PROXY_HOPS` (see
  `.env.example`).
- `tests/test_access_checks.py` checks every endpoint for login, role and tenant: a new
  endpoint must be added to the role matrix in `tests/test_roles.py`.


## Deploying the ingestion worker
The worker reads documents and websites in the background (B14-B16, decisions 0015, 0018,
0025). It is a **Celery worker, not a web service**: no port, no `/health/`, no public
address. It takes jobs from Redis and reports back to core-service.

**Image.** Build from the repo root with `services/ingestion_worker/Dockerfile` and the build
argument `SERVICE_DIR=services/ingestion_worker` (optional `OCR_LANGUAGES`, default `en,hi`:
the OCR models baked into the image; rebuild after changing it). The image is large: CPU-only
PyTorch, Docling's models and Chromium for JavaScript pages. Builds take long; later builds
reuse the cached layers until `requirements.txt` changes.

**Start command.** The image's default (do not override it unless you split queues):
```
celery -A config worker -Q ingestion-priority,ingestion,ingestion-rich --concurrency 1 --loglevel INFO
```
One job at a time (`--concurrency 1`, prefetch 1): reading is heavy, and a busy worker never
holds back jobs another worker could take. To add capacity, start more workers with the same
image (more replicas); to keep first uploads fast while Gemini works, a second worker can
take only `-Q ingestion-rich`.

**Before each deploy: database migrations** (the worker owns the `ingestion` schema:
chunks, source state, pages). Use it as the pre-deploy command:
```
python manage.py migrate --noinput
```
chat-service reads `ingestion.chunks` with the read-only role `nexora_chat_reader`: on a new
database, run `docker/postgres/init/02-chat-role.sh` once (as on laptops, see
Troubleshooting), after the worker's first migration.

**Settings** (environment variables; names and defaults in `.env.example`):
- Same as every service: `SERVICE_NAME=ingestion-worker`, `DB_SCHEMA=ingestion`, `DB_*` /
  `APP_DB_PASSWORD`, `DJANGO_SECRET_KEY`, `SERVICE_TOKEN_SECRET` (same value as core),
  `CELERY_BROKER_URL` (the same Redis as core), `CORE_SERVICE_URL` (core's internal address).
- File storage: `S3_ENDPOINT_URL` (empty = Amazon S3), `S3_ACCESS_KEY_ID`,
  `S3_SECRET_ACCESS_KEY`, `S3_BUCKET`, `S3_REGION`.
- Reading: `EXTRACTION_*` (strategy and engines), `CRAWL_*` (limits, file size,
  `CRAWL_JS_ENABLED`).
- Gemini: `GEMINI_API_KEY` and `GEMINI_*`. **A free key only for public test documents**
  (Google may use the data); for client documents use Vertex AI (`GEMINI_USE_VERTEX=true`,
  `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, the server's service account, no key).
  Free tier: keep `GEMINI_MIN_SECONDS_BETWEEN_CALLS` at 7 or more.
- Never needed here: `VAULT_MASTER_KEY`, `JWT_SECRET_KEY`.

**Memory and Chromium.** Docling and its models need several GB of memory: start generously
and watch the memory graph during a large PDF. Chromium needs more shared memory than many
platforms give (`shm_size: 1gb` in docker-compose); if JavaScript pages crash the browser and
the platform cannot raise it, set `CRAWL_JS_ENABLED=false` (plain HTML pages are still read).

**Scheduled job** (every 30 minutes, same image and settings, e.g. a cron service):
```
python manage.py resend_stuck_versions
```
It reports again and resends the work of versions that look stuck (a lost batch, or core was
down when "ready" was sent). Safe to run twice.

**Deploying a new version.** A job that is running when the worker stops is not lost: jobs
leave Redis only when finished (`acks_late`), so it runs again on the new worker (every task
is safe to run twice). Long jobs stop after 15 minutes and report "failed".

**Checks.** The worker is healthy when it answers `celery -A config inspect ping` (the
docker-compose health check). Celery logs every job when it is received and when it
succeeded or failed. Typical problems:
- Sources stay **Queued**: no worker is running or it cannot reach Redis
  (`CELERY_BROKER_URL`). Jobs sent while no worker ran wait in Redis and start when it does
  - unless Redis was restarted without keeping its data: then open the source and send it
  again (e.g. "Read website again").
- Sources stay **Partially ready** for long: rich pages wait for Gemini; check the log for
  429 (raise `GEMINI_MIN_SECONDS_BETWEEN_CALLS`) and run `resend_stuck_versions`.
- **Failed** right away: open the source in the dashboard; the message says why (too large,
  password-protected, website not reachable, blocked by bot protection).

## Manual end-to-end tests (B34)
The whole product on the deployment, step by step (dashboard, website reading, widget,
history, two companies): [`docs/manual-tests.md`](docs/manual-tests.md). Run it after a
bigger deploy and before demos; record the results in the PR or issue.

## Token vault (B27)
Sensitive form answers (Aadhaar, PAN, any field marked `sensitive`) are stored only in
forms-service's vault, encrypted (decision 0024). Everyone else - the dashboard, the widget,
chat-service, the AI model, logs - only sees a token (`vt_...`) or a masked value
(`XXXX XXXX 5246`).

- **`VAULT_MASTER_KEY`**: 32 random bytes, base64, **only** for forms-service (and its
  daily cron job). Create it with a secure random generator, never `Get-Random`:
  ```powershell
  $b = New-Object byte[] 32; [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b)
  ```
  or `openssl rand -base64 32`. Never paste it in chat, commits or screenshots.
- **Back it up** in the secret store, separately from database backups: without it, no stored
  value can be read again (by design).
- forms-service **refuses to start** without a valid key. CI creates a random key per run
  (masked in the logs).
- Kept for `FORMS_VAULT_KEEP_DAYS_CONFIRMED` (30) days after a submission is confirmed and
  `FORMS_VAULT_KEEP_DAYS_UNFINISHED` (7) when it is never finished; a daily purge removes
  expired values (the command name comes with the vault code).
- Until the open question in 0024 point 8 (UIDAI rules, 30 days) is answered: **no real
  Aadhaar or PAN numbers** on the demo.

## Retrieval (B20)

Finding the chunks that answer a question, in chat-service (details:
`docs/decisions/0020-retrieval.md`):

- `retrieval.search.search(tenant_id, masked_question)` returns `relevant` and the best
  chunks (text, url, page, scores). `relevant: false` = nothing close enough: the chatbot
  says it does not know instead of guessing.
- Meaning (pgvector) and keywords (full-text, for prices and codes), merged; only the active
  version of each source; only the tenant's own chunks (Row-Level Security + filter).
- Runs as the read-only role `nexora_chat_reader` (needs `CHAT_DB_PASSWORD` in `.env` and
  the role, see "Add the read-only chat role to an existing database").
- The question must already be masked by the privacy layers (the chat flow does that).
- Quality on real Gemini embeddings (fake test data, free key is fine):
  `docker compose exec -e GEMINI_API_KEY=<key> chat pytest -m quality -s tests/test_retrieval_quality.py`
## Security tests (B33)

Attack-style tests that pass only if the attack fails (details: `docs/security-tests.md`):
another company's data, raising roles, misused or forged keys and tokens, personal data in
tables or logs, and database roles that could open more than they should.

    docker compose exec core pytest -q -m security


## Usage analytics and plan limits (B31)

Details: `docs/decisions/0021-usage-and-quotas.md`.

- Services report usage to core (`POST /internal/v1/usage-events`): messages, AI tokens,
  response times, unanswered questions, escalations. Before answering, chat-service asks
  `GET /internal/v1/quota?metric=messages` and refuses with `429 quota_exceeded` when
  `allowed` is false.
- Dashboard (owner, admin, viewer): `/v1/analytics/summary`, `/v1/analytics/unanswered-questions`,
  `/v1/usage`.
- Limits per calendar month (UTC) in `USAGE_PLANS` (`services/core/config/settings.py`);
  only messages are limited. A company's first month gets the limit for the days left.
- Change a company's plan: `docker compose exec core python manage.py set_plan <tenant_id> <plan>`
