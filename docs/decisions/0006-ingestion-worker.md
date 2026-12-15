# 0006 - Ingestion worker (B14)

- **Status:** Accepted (Kiran + Aarti)
- **Date:** 2026-12-05
- **Amended:** 2026-12-15, crawl order, section and bot protection (see "Amendment" below)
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

## Crawler (PR 2)
10. **Scrapy in a new process for every crawl** (`python -m ingestion.crawler.run`): Scrapy's
    engine (Twisted) can only start once per process. The task waits for it, kills it when the
    Celery time limit hits, and reads the pages from a temporary folder one by one (never all
    in memory).
11. **Rules of the spider:** same website (host with or without `www.`) and, since the
    amendment below, only the start page's section; `robots.txt`, one
    request at a time with `CRAWL_REQUEST_DELAY_SECONDS` (1 s) between them, no cookies, at
    most 5 redirects, only HTML pages are saved and followed. Depth is counted by the spider
    (`max_depth` = link clicks from the start URL; 0 = only the start page).
12. **The start page decides:** if it cannot be read (HTTP error, robots.txt, not HTML, too
    large, unsafe redirect, timeout), the crawl fails with a plain message. Other pages that
    fail are skipped.
13. **JavaScript pages:** a page with under 200 characters of visible text and at least one
    `<script>` is read again with headless Chromium (scrapy-playwright); if the browser fails,
    the plain version is kept. The browser blocks images, fonts and media, and runs the SSRF
    check on every request it makes. `CRAWL_JS_ENABLED=false` turns this off. The image grows
    by about 400 MB (Chromium headless shell).
14. **Tests** crawl a small website started by the test on 127.0.0.1. The SSRF check lets that
    one address through only when a test passes it explicitly (`test_hosts`); the setting
    cannot be set from `.env`.

## Amendment (2026-12-15): closest pages first, the start page's section, bot protection
Manual crawls of 5 public sites (15 pages each) showed three problems:
- only the start page came from the section asked for: Scrapy took the **last link of a page
  first** (the footer: license, copyright), so a small `max_pages` budget went deep into
  unrelated pages, and a crawl of a French section went on in English;
- a strict "only under the start folder" rule (first version of this amendment) misses hub
  pages: gov.uk's `/browse/driving` links to its guides at `/vehicle-tax`, outside the folder;
- a help centre answered with a bot-protection page ("Client Challenge") that was saved as if
  it were content.

15. **Breadth-first:** the start page, then every page 1 click away, then 2 clicks ... (deeper
    links get a lower Scrapy priority; FIFO queues keep page order within a depth).
    `max_depth` keeps its meaning.
16. **The start page's section:** pages under the start page's folder are crawled
    (`/3/tutorial/` → `/3/tutorial/...`; `/learn` → `/learn` and `/learn/...`;
    `/help/index.html` → `/help/...`; the root `/` → the whole website, as before), from links
    anywhere on the page (menus included). The section is taken from the start page's final
    URL (after redirects).
17. **One step out, from the main content only:** a page outside the section is saved when a
    section page links to it from its **main content** (`<main>`, `<article>`,
    `role="main"`; without those, everything except `nav`, `header`, `footer`, `aside` and
    their ARIA roles), and nothing is followed from it. Links outside the section that are only
    in menus, headers, footers or sidebars are ignored (privacy, careers, shop ...).
18. **Bot protection:** pages that are a bot-protection wall (known titles such as "Client
    Challenge", "Just a moment...", "Attention Required", or known challenge scripts; small
    pages only) are never saved and never retried with the browser. If the start page is one,
    the crawl fails with: "The website blocks automated reading (bot protection). Allow
    NexoraBot in the website's protection settings, or upload the content as documents." We do
    not try to get around such protection.
- A client who wants the whole website enters its root. A choice between "this section" and
  "whole website" in the client's settings would be a core.yaml change (later, Aarti).

## Consequences
- core-service (B13) must send tasks with `queue="ingestion"` and accept a repeated
  `ingesting` for the same version (docs/contracts/celery-tasks.md).
- After B14 a url source stays `ingesting`; B16 sets `ready` with `chunk_count`.
- Files (B15) and learned answers (B16) are skipped by the worker until those tasks.
