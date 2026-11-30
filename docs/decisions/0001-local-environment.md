# 0001 - Local development environment (B02)

- **Status:** Accepted (Aarti + Kiran)
- - **Date:** 2026-11-29 (updated 2026-11-30: test database fix, see section 3)
- **Task:** B02 - Local environment with Docker Compose

## Context
Both developers work on Windows with Docker Desktop (WSL2). We need one command
(`docker compose up -d`) that starts the shared infrastructure every service uses:
PostgreSQL + pgvector, Redis and S3-compatible file storage.
In production the database is Supabase and file storage is Amazon S3 (both outside Docker).

## Decisions

### 1. Versions
| Item | Choice | Why |
|---|---|---|
| Python | 3.12 (`python:3.12-slim`) | spaCy (used by Presidio), Docling and PyMuPDF are well tested on it |
| Django | `Django~=5.2.0` (LTS) | Security fixes until April 2028 |
| Django REST Framework | `djangorestframework~=3.16.0` | Officially supports Django 5.2 |
| Celery | `celery[redis]~=5.5.0` | Current stable line; `[redis]` adds the Redis client |
| drf-spectacular, Uvicorn | Install, then freeze the version that works | They change often |
| PostgreSQL + pgvector | `pgvector/pgvector:0.8.0-pg17` | Pins both Postgres (17) and pgvector (0.8.0) |
| Redis | `redis:7.4-alpine` | |
| File storage | `chrislusf/seaweedfs:4.55` | See decision 5 |

### 2. Docker Compose
- B02 contains the **infrastructure only**. App services (core, chat, voice, forms,
  ingestion-worker) are added to `docker-compose.yml` in **B03** (Aarti, reviewed by Kiran),
  because their Dockerfiles are created in B03.

| Compose service | Image | Port on laptop |
|---|---|---|
| postgres | pgvector/pgvector:0.8.0-pg17 | 5432 |
| redis | redis:7.4-alpine | 6379 |
| seaweedfs | chrislusf/seaweedfs:4.55 | 8333 (S3 API), 8888 (file browser) |
| seaweedfs-init | same image, one-time job: creates the bucket | - |
| core / chat / voice / forms (B03) | built from `services/...` | 8001 / 8002 / 8003 / 8004 |
| ingestion-worker (B03/B14) | built from `services/ingestion_worker` | - |

- Ports are bound to `127.0.0.1`, so only the developer's own laptop can reach them.
- Named volumes `pgdata` and `seaweedfsdata`: data survives `docker compose down`
  (`docker compose down -v` deletes it).
- Healthchecks: postgres `pg_isready`, redis `redis-cli ping`, seaweedfs `GET /healthz` on the S3 port.
- App services' healthcheck (B03) uses Python's `urllib` on `/health/` (slim images have no curl).
- All containers read `.env` via `env_file: .env`; per-service values
  (`SERVICE_NAME`, `DB_SCHEMA`) go in each service's `environment:`.

### 3. Database
- One database: `nexora`.
- One schema per service: `core`, `chat`, `voice`, `forms`, `ingestion`.
  Each service connects with `search_path = <its schema>, public`.
  Why: every Django service creates its own `django_migrations`, auth and contenttypes
  tables; separate schemas stop them clashing while it stays one Postgres (same as Supabase).
-- Init script `docker/postgres/init/01-init.sh` (runs only when the data volume is empty) creates:
  - role `nexora_app`: LOGIN, **NOSUPERUSER, NOBYPASSRLS**, **CREATEDB**, NOCREATEROLE,
    password from `APP_DB_PASSWORD`;
  - in the app database **and in `template1`**: `CREATE EXTENSION vector` (in `public`)
    and the 5 schemas, owned by `nexora_app` (so it can run migrations);
  - app database time zone UTC.
- **Why CREATEDB and `template1` (added 2026-11-30, from Aarti's B02 review):**
  Django and pytest create a temporary `test_nexora` database for tests.
  `nexora_app` needs CREATEDB to create it, and every new database is copied from
  `template1`, so `template1` must already have pgvector and the schemas
  (`nexora_app` cannot install pgvector itself). CREATEDB does not affect
  Row-Level Security: the role is still NOSUPERUSER and NOBYPASSRLS.
- Services **never** connect as `postgres` (superusers ignore Row-Level Security).
- Because `nexora_app` owns the tables, B09 uses `ALTER TABLE ... FORCE ROW LEVEL SECURITY`
  so RLS applies to it too.
- Tenant setting name for RLS: `app.tenant_id` (set per request with `SET LOCAL`, B09).
- All times in UTC (`USE_TZ = True`, `TIME_ZONE = "UTC"`).

### 4. Redis
- Database 0: Celery broker → `CELERY_BROKER_URL=redis://redis:6379/0`
- Database 1: cache → `REDIS_CACHE_URL=redis://redis:6379/1`

### 5. File storage: SeaweedFS instead of MinIO
- **Original plan:** MinIO as the local stand-in for S3.
- **Problem (found 2026-11-29):** MinIO's free Docker images are no longer published.
  `docker pull minio/minio` → "repository does not exist"; `quay.io/minio/minio` → 401.
  Using MinIO would mean building and maintaining our own image from source.
- **Decision:** use **SeaweedFS** (Apache 2.0, S3-compatible API, published images).
  Agreed by Aarti and Kiran.
- Tested: login with keys, upload, download, wrong key rejected (403),
  anonymous request rejected (403).
- **No effect on service code:** services only use the `S3_*` settings and the standard
  S3 API (boto3). Production still uses Amazon S3.
- Bucket: `nexora-local` (private), created by `seaweedfs-init` (skips it if it exists).
- S3 login keys come from `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` in `.env`;
  `docker/seaweedfs/entrypoint.sh` writes SeaweedFS's login file from them at start.
- Two endpoints, because a pre-signed URL only works with the host name it was signed for:
  - `S3_ENDPOINT_URL=http://seaweedfs:8333`: used by containers (inside Docker);
  - `S3_PUBLIC_ENDPOINT_URL=http://localhost:8333`: used when signing URLs for Postman/browser.

### 6. Environment variables
- Every setting is listed with dummy values in `.env.example` (the repo is public).
- Each developer runs `copy .env.example .env`; `.env` is git-ignored.

### 7. Repo-wide files
- `.gitattributes` with `* text=auto eol=lf`: we both use Windows (CRLF), and files run
  inside Linux containers fail with CRLF.
- `.dockerignore` in the repo root (the build context is the root): excludes `.git`, `.env`,
  `.venv`, `__pycache__`, `docs` and caches.

## Consequences / follow-ups
- **B03:** add the app services to `docker-compose.yml` following decision 2.
- **B09:** enable RLS with `FORCE ROW LEVEL SECURITY` and use `app.tenant_id`.
- If port 5432 is already used on a laptop (e.g. PostgreSQL installed on Windows),
  stop that service, see README → Troubleshooting.
  - Local databases created before 2026-11-30 do not have the test database fix:
  run `docker compose down -v` once (deletes local data), then `docker compose up -d`.

  