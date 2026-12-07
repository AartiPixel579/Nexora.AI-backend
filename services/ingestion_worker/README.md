# ingestion-worker (B14)

Background worker that reads approved knowledge sources: crawls websites and stores the raw
pages (B14); later parses files (B15) and chunks + embeds everything (B16).
Decisions: `docs/decisions/0006-ingestion-worker.md`. Task contract:
`docs/contracts/celery-tasks.md`.

| File | What |
|---|---|
| `config/celery.py` | The Celery app (settings `CELERY_*` in `config/settings.py`) |
| `ingestion/tasks.py` | The three tasks from the contract; tenant + request ID per job; retries |
| `ingestion/pipeline.py` | The steps of each task (tested with a fake core) |
| `ingestion/core_client.py` | Calls to core-service's internal endpoints (service token) |
| `ingestion/storage.py` | Raw pages + `manifest.json` in SeaweedFS / S3 |
| `ingestion/url_safety.py` | SSRF protection: only public websites |
| `ingestion/fetcher.py` | Fetches pages (PR 1: only the start page; PR 2: Scrapy crawler) |

## Run
```powershell
docker compose up -d --build --wait ingestion-worker
docker compose logs -f ingestion-worker      # Ctrl+C to stop watching
docker compose restart ingestion-worker      # after changing code (no auto-reload)
```

## Test
```powershell
docker compose exec ingestion-worker pytest -q
```
Storage tests use the real SeaweedFS from docker-compose; files are written under random
tenant IDs and deleted again.

## Send a job by hand (until core-service sends them, B13)
```powershell
docker compose exec ingestion-worker python -c "from config import celery_app; celery_app.send_task('ingestion.delete_tenant_storage', kwargs={'tenant_id': '00000000-0000-4000-8000-000000000001'}, queue='ingestion')"
docker compose logs --tail 20 ingestion-worker
```
`ingestion.ingest_source` needs core-service's internal endpoints (B13); until then it logs
that core answered 404 and stops (`source_gone`).
