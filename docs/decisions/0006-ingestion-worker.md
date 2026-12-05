# 0006 - Ingestion worker (B14)

- **Status:** Accepted (Kiran + Aarti)
- **Date:** 2026-12-05
- **Task:** B14 - Celery worker with Redis, crawling of approved website links

## Context
Approved knowledge sources must be read in the background: crawl the website, store the raw
pages, then (B15/B16) parse, chunk and embed them. The worker opens URLs that clients give us,
from inside our network, so it must be safe against SSRF.

## Decisions
1. **Service `services/ingestion_worker`**, built from the B03 template: Django settings,
   logging and platform-common, but it runs **Celery** instead of Uvicorn (no web server).
   Django is kept because B16 writes the chunks with Django's database connection.
2. **Celery with Redis db 0**, queue `ingestion`, JSON only (never pickle). `acks_late` +
   `reject_on_worker_lost` + prefetch 1: a job that was running when the worker stopped runs
   again, so every task is safe to run twice. Time limit 14 min (soft, reports `failed`) /
   15 min (hard).
3. **Retries:** core-service or file storage unreachable -> retry up to 5 times with growing
   random pauses (at most 16 minutes each). After the last try: report `failed`. A crawl error
   (site down, 404, too large, unsafe address) is not retried: it is reported as `failed`
   with a plain message for the client.
4. **Libraries:** httpx (calls to core and page fetching), boto3 (S3 / SeaweedFS),
   celery + redis. PR 2 adds Scrapy and scrapy-playwright (one crawler, Chromium only for
   pages that need JavaScript) instead of Crawlee.
5. **Raw pages in file storage, no database tables in B14:**
   `tenants/{tenant_id}/sources/{source_id}/v{version}/raw/...` + `manifest.json`.
   One folder per tenant, so `ingestion.delete_tenant_storage` removes everything at once.
   The code only ever deletes inside one tenant's folder.
6. **SSRF protection before every request and every redirect:** only http/https, ports 80/443,
   no `user:password@`, no single-label or `.local` / `.internal` names (Docker service names),
   and every resolved IP must be public (blocks private, loopback, link-local such as the cloud
   metadata address 169.254.169.254, carrier-grade NAT, multicast; IPv4 inside IPv6 too).
   Known gap: DNS rebinding (the name resolves differently when the HTTP client connects);
   production adds an egress firewall/proxy for that (deploy tasks).
7. **Crawl limits:** pages and depth per client from core (`TenantSettings.crawl`, sent as
   `InternalKnowledgeSource.crawl`; defaults 200 pages / depth 10). The same for every client,
   from `.env`: 5 MB per page, 20 s per page, 10 min per crawl, user agent `NexoraBot/1.0`;
   PR 2 adds same host only, `robots.txt` and 1 request per second per site.
8. **Tests:** core-service is replaced by an in-memory fake (B13 is not built yet) that checks
   every call's service token and tenant. File storage tests use the **real SeaweedFS** from
   docker-compose, under random tenant IDs that are deleted after each test (no fake S3
   library).
9. **Split into two PRs:** PR 1 = worker, tasks, core client, storage, SSRF guard, and a
   placeholder that fetches only the start page; PR 2 = the real crawler.

## Consequences
- core-service (B13) must send tasks with `queue="ingestion"` and accept a repeated
  `ingesting` for the same version (docs/contracts/celery-tasks.md).
- After B14 a url source stays `ingesting`; B16 sets `ready` with `chunk_count`.
- Files (B15) and learned answers (B16) are skipped by the worker until those tasks.
