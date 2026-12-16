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
| `ingestion/extraction/` | Engines (PyMuPDF, pypdfium2, Docling, Gemini), the per-page router, the extraction process (B15) |
| `ingestion/web_text.py` | Web page HTML to clean Markdown: own rules, trafilatura as backup (0019) |
| `ingestion/crawl_cli.py` | Crawl one website by hand and save the pages (manual checks) |
| `ingestion/chunking.py` | Cuts Markdown (documents, web pages) into chunks by section, with page and section path (B16) |
| `ingestion/indexing.py` | Pages → chunks → Gemini embeddings (768) → stored chunks, with page counts (B16) |
| `ingestion/chunk_store.py` | Writes and deletes chunks in Postgres: one partition per tenant, RLS (B16, 0004) |
| `ingestion/migrations/` | The `chunks` table (partitioned by tenant, HNSW + full-text indexes, RLS) and `source_state` (current version, deleted) (B16) |
| `ingestion/embedding/` | Gemini embeddings and the embedding benchmark (0017, B16) |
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

## Database tables (B16)
Since B16, `ingestion.ingest_source` ends with chunks in the database and status `ready`
(chunk and page counts). Every source is embedded with Gemini: with the free key on a laptop,
**public test documents only** (decision 0018, point 7).

Fast first (decision 0015, B15 part 3): for a PDF, pass 1 makes the pages with a text layer
searchable at once (`partially_ready`) and sends the pages left for the rich engine
(`EXTRACTION_STRATEGY`: hybrid = difficult pages, rich_first = all) to queue
`ingestion-rich` as `ingestion.rich_pages` batches of 5 pages. The batch that finishes the
last page sends `ready`. The page table `source_pages` keeps track of which pages are done.
Locally one worker reads all three queues (see the Dockerfile); production runs separate
workers per queue. Websites, DOCX files and learned answers (decision 0013: question +
answer from core, one text without pages) are done in one pass.

If a worker dies for good or a queue is lost, a version can stay `partially_ready` (or
`ingesting` for a scan-only PDF). This finds such versions and sends their counters and rich
batches (or `ready`) again; everything it does is safe to repeat. Production runs it
regularly (e.g. every 30 minutes):
```powershell
docker compose exec ingestion-worker python manage.py resend_stuck_versions --dry-run
docker compose exec ingestion-worker python manage.py resend_stuck_versions --minutes 120
```
The worker owns the `chunks` table in schema `ingestion` (decision 0004). After pulling new
migrations (Postgres must be running):
```powershell
docker compose up -d postgres
docker compose run --rm --no-deps ingestion-worker python manage.py migrate
```
chat-service's read-only role (`nexora_chat_reader`) gets `SELECT` on `chunks` (and on core's
`knowledge_active_versions` view, if core's migration ran first) here, if the role exists. If
you create the role later, run `docker/postgres/init/02-chat-role.sh` again (README in the
repo root): it grants both.

## Crawl a real website by hand (no core-service needed)
```powershell
docker compose exec ingestion-worker python manage.py shell -c "from ingestion.crawl import crawl_site; [print(p.status_code, p.rendered, len(p.body), p.final_url) for p in crawl_site('https://docs.python.org/3/tutorial/', {'max_pages': 5, 'max_depth': 1})]"
```

Or save every fetched page with a summary (public websites only; worker image only):
```powershell
docker compose run --rm --no-deps ingestion-worker python -m ingestion.crawl_cli https://docs.python.org/3/tutorial/ --max-pages 15
```
Writes `local-documents/crawl/<site>/` (git-ignored): `pages/001.html ...`, the clean text of
each page as `pages/001.md` (0019), `pages.csv` (status, Chromium yes/no, size, visible words,
title, text method and words) and `summary.md`.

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

## Evaluate the extraction (B15 part 2)
1. Put the test documents (public, non-confidential, max 25 MB / 500 pages) in
   `services/ingestion_worker/local-documents/` (git-ignored), with a `documents.csv`:
   `file,type,language,source_url`, type = digital | tables | columns | scanned | docx,
   language = en | hi.
2. Optional, for 10-15 documents: `<file>.reference.md` next to the file with the correct
   text. Put `<!-- page N -->` before each page to check only some pages.
3. Try 3 documents first, then all (Docling on a CPU is slow: plan an hour or more):
   ```powershell
   docker compose exec ingestion-worker python -m ingestion.extraction.evaluate local-documents --limit 3
   docker compose exec ingestion-worker python -m ingestion.extraction.evaluate local-documents
   ```
   To test only some files: `--only gen-scan-en-01.pdf,real-policy-01.pdf` (names as in
   documents.csv). Docling only: `--setups rich-docling,hybrid-pymupdf,hybrid-pypdfium2`.
4. Results: `local-documents/results/summary.md` and `results.csv`; the extracted texts are in
   `local-documents/results/<setup>/`. Fill in `local-documents/scores.csv` (1-5) by reading them.
5. **Gemini** (rich engine for scans, tables and columns): put your free key from Google AI
   Studio in `.env` (`GEMINI_API_KEY=...`, never committed) and keep
   `GEMINI_MIN_SECONDS_BETWEEN_CALLS=7` for the free tier. Free tier = Google may use the data:
   **public test documents only**. Gemini setups run only when named:
   ```powershell
   docker compose run --rm --no-deps ingestion-worker python -m ingestion.extraction.evaluate local-documents --setups gemini-first,hybrid-gemini
   ```
   `gemini-first` = Gemini reads every page, PyMuPDF only where Gemini fails or changed the
   text (`EXTRACTION_STRATEGY=rich_first` in the worker); `hybrid-gemini` = Gemini only for
   difficult pages.
   The summary adds tokens per page, estimated cost per 1,000 pages and the **flagged pages**
   (missing, empty, cut off, or different from the page's text layer): read those by hand.
6. **Expected vs extracted, document by document** (plain Python, no Docker needed):
   ```powershell
   cd services\ingestion_worker
   python -m ingestion.extraction.compare local-documents --type scanned
   ```
   Opens nothing by itself: open `local-documents\results\compare-scanned.html` in the
   browser. Any type from documents.csv works (`--type tables`, `columns`, `digital`).
7. Copy `documents.csv` to `docs/reports/b15-documents.csv` and fill in
   `docs/reports/b15-extraction.md`. Never commit the documents themselves.

## Embedding benchmark (decision 0017, B16 part 1)
Which vector size finds the right chunk, in English and Hindi. It reuses the texts the B15
evaluation extracted (`local-documents/results/hybrid-gemini/`, DOCX from `rich-docling/`):
no document is read again, and no Docling.
1. `local-documents/embedding-questions.csv` (git-ignored, like the documents):
   `id,language,question,answer,file`. `answer` = words copied from the extracted text that
   answer the question (a chunk is right when it contains them; `||` between alternatives),
   `file` = optional, the answer must come from that file, `language` = a label such as
   `en`, `hi`, `hi-en` (Hindi question, English text).
2. Run (free tier: public documents only; `--pause 15` keeps under its token limit):
   ```powershell
   docker compose run --rm --no-deps ingestion-worker python -m ingestion.embedding.benchmark local-documents --pause 15
   ```
   Default sizes `--dimensions 1536,768`. Vectors are kept in
   `local-documents/results/embedding/`: running again embeds only new chunks and questions.
3. Results: `local-documents/results/embedding/summary.md` (recall@1, recall@5, MRR per size
   and language, and the questions whose right chunk was not first).
