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
| `ingestion/crawl.py` | Runs one crawl in a new process and hands the pages over one by one |
| `ingestion/crawler/spider.py` | The Scrapy spider: same website, limits, robots.txt, SSRF check, JavaScript pages |
| `ingestion/crawler/run.py` | The crawler process and its Scrapy settings |
| `ingestion/extract.py` | Downloads an uploaded file, checks it, runs one extraction in a new process |
| `ingestion/extraction/` | Engines (PyMuPDF, Docling), the per-page router, the extraction process (B15) |
| `ingestion/pages.py` | `Page` and `CrawlError` (no Django, used by both processes) |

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
tenant IDs and deleted again. Crawler tests crawl a small website that the tests start on
127.0.0.1 (the SSRF check lets only that test address through, and only when a test asks).

## Crawl a real website by hand (no core-service needed)
```powershell
docker compose exec ingestion-worker python manage.py shell -c "from ingestion.crawl import crawl_site; [print(p.status_code, p.rendered, len(p.body), p.final_url) for p in crawl_site('https://docs.python.org/3/tutorial/', {'max_pages': 5, 'max_depth': 1})]"
```

## Send a job by hand (until core-service sends them, B13)
```powershell
docker compose exec ingestion-worker python -c "from config import celery_app; celery_app.send_task('ingestion.delete_tenant_storage', kwargs={'tenant_id': '00000000-0000-4000-8000-000000000001'}, queue='ingestion')"
docker compose logs --tail 20 ingestion-worker
```
`ingestion.ingest_source` needs core-service's internal endpoints (B13); until then it logs
that core answered 404 and stops (`source_gone`).

## Extract a document by hand (no core-service needed)
Copy a PDF into the worker folder first (e.g. `services/ingestion_worker/sample.pdf`, never commit it):
```powershell
docker compose exec ingestion-worker python -m ingestion.extraction.cli sample.pdf
```
Prints the engine per page, the time, and the start of the Markdown text.
