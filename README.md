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
- **psql shows `(END)` and the terminal seems stuck:** that is the pager. Press `q`.
- **Tests fail with `permission denied to create database`, or the test database has no
  pgvector:** your local database was created before the test database fix (2026-11-30).
  Run `docker compose down -v` (deletes local data), then `docker compose up -d`.