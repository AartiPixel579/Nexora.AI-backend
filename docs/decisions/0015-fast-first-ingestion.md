# 0015 - Fast first, improve in the background (ingestion)

- **Status:** Accepted (Kiran + Aarti)
- **Date:** 2026-12-09
- **Applies to:** B15 (extraction), B16 (chunks + index), ingestion worker queues;
  core-service source status (Aarti, B13) and retrieval (Aarti, B20)
- **Builds on:** 0004 (chunk storage), 0006 (ingestion worker), 0007 (document extraction)
- **Amended by:** [0018](0018-document-reading-engines.md): the rich engine is Gemini (not
  Docling), and with `rich_first` pass 2 reads **every** page, not only the difficult ones.
  See "Amendment (0018)" at the end.

## Context
A client trying the product uploads a few documents of 25+ pages. Docling needs about 1-2.5
minutes per scanned page on a 2-core CPU (B15 evaluation), and a whole document only became
searchable after every page was done. The client waits many minutes before the chatbot can
answer anything: a bad first impression. Most pages of most documents have a text layer that
PyMuPDF reads in milliseconds.

## Decision
1. **Two passes per document.**
   - **Pass 1 (fast):** the fast engine (PyMuPDF) reads every page that has a text layer.
     Those pages are chunked, embedded and indexed **at once**.
   - **Pass 2 (background):** the rich engine (Docling) re-reads only the *difficult* pages
     (tables, two or more columns, little or no text = scans; the hybrid rules of 0007) and
     **replaces** the pass-1 chunks of exactly those pages. Scanned pages have no pass-1 text,
     so they only become searchable after pass 2.
   - DOCX: Docling's DOCX reader needs no models and is fast, so a DOCX is done in one pass.
   - URL sources: every crawled web page is one "page".
   - DOCX and learned answers have no real pages: `pages_total`, `pages_ready` and
     `pages_failed` stay `null`, and they go straight from `ingesting` to `ready`.
2. **Page-level readiness.** A page is indexed as soon as its text is ready. Per source and
   version the worker tracks `pages_total`, `pages_ready` and `pages_failed`, and reports
   them to core with the status (`pages_ready + pages_failed <= pages_total`).
3. **Status flow** (core's `KnowledgeSourceStatus`, existing values kept, one value added):
   `pending -> approved -> ingesting -> partially_ready -> ready | failed`.
   - `partially_ready`: **at least one** page is searchable, pass 2 is still running. A
     document with no searchable page after pass 1 (every page a scan) stays `ingesting`
     until the first rich batch makes a page searchable.
   - `ready`: every page was handled. Pages that could not be read are counted in
     `pages_failed` and named in `status_detail`; the source is still usable.
   - `failed`: no page could be read at all, also after pass 2 (e.g. a broken file, or OCR
     failing on every page of a scan). Only possible **before** `partially_ready`: once pages
     are searchable, the job always ends with `ready`. Core ignores backwards updates
     (`ingesting` after `partially_ready`, anything but `ready` after `ready`, `failed` after
     `partially_ready`).
   - Counters: `pages_ready` = searchable pages (a page with pass-1 text whose Docling pass
     fails stays ready); `pages_failed` = pages with no usable text. A page only goes from
     open to ready or to failed, never back, so both only grow. `chunk_count` is sent with
     `partially_ready` (growing) and `ready`.
   The names `pending` and `processing` are **not** used: `pending` already means "waiting for
   approval", and `ingesting` already means "being processed".
4. **Which version answers questions (`active_version`).**
   - **First upload** (no active version yet): searchable page by page; the version becomes
     active at its first `partially_ready`.
   - **Re-upload** (new version of a source that already has an active version): the old
     version stays searchable until the new one is `ready`. The worker sends `ready` **first**
     and only then deletes the chunks of **all other versions** (core switches
     `active_version` on `ready`; leftover old chunks are harmless because retrieval only
     searches `active_version`, and the next run removes them). The chatbot never mixes pages
     of two versions.
5. **Chunk replacement by page.** Every chunk is stored with `source_id`, `version`,
   `page_number` (`null` for DOCX and learned answers; for websites the page's position in the
   crawl, plus its URL for citations) and `revision` (`1` = fast pass, `2` = Docling pass).
   Pass 2 deletes a page's revision-1 chunks and inserts its revision-2 chunks **in one
   transaction**, so a search never sees a page twice or not at all (B20 relies on this).
6. **Separate queues and workers.**
   | Queue | Who sends | What | Worker (production) |
   |---|---|---|---|
   | **`ingestion-priority`** | core: first uploads of a tenant (rule below) | `ingest_source` | its own fast worker, so first uploads never wait |
   | `ingestion` | core: everything else | `ingest_source`, deletes | fast worker(s) |
   | `ingestion-rich` | the worker itself | pass 2 page batches (Docling) | rich worker(s), 1 job each (2-4 GB memory per job) |
   Pass 2 never blocks pass 1 of another document, because Docling runs in its own workers.
   Priority rule (core decides when sending): the tenant has no source that is `ready` or
   `partially_ready` yet.
7. **Parallel page batches.** Pass 2 splits a document's difficult pages into batches of 5
   pages (`ingestion.rich_pages`); several rich workers can work on one document at the same
   time. The last batch to finish notices that every page is done (page table in the
   `ingestion` schema, under a per-source advisory lock) and reports `ready`. No Celery chord
   (we run without a result backend).
8. **One lock per source for writing and deleting chunks.** A row per source in the
   `ingestion` schema holds its current version and a deleted flag. Every chunk write and
   `ingestion.delete_source` take the same per-source advisory lock and check that row first,
   so a batch of an outdated version (v3 uploaded during v2's pass 2) or of a deleted source
   never writes chunks.
9. **Progress updates are monotonic.** Batches finish in any order. The worker sends the
   counters it reads from the page table; core keeps the highest `pages_ready` for a version
   and never moves the status backwards (a late `partially_ready` after `ready` is ignored).
10. **Speed target, measured in the B15 report and checked again in B16:**
   *a 25-page digital PDF is searchable within 1 minute* (from the job starting to all 25 pages
   indexed). The report also gives scanned pages per minute per rich worker.
   If scans stay far too slow for clients, the fallback is **AWS Textract for scanned pages
   only**, as a new rich engine (decision 0007 makes engines swappable). Textract is an
   external processor of client documents: it needs a privacy/DPA check, an AWS region decision
   and a cost estimate (priced per page) before use. Not part of this decision.

## Consequences
- Contract: new status `partially_ready` and fields `pages_total`, `pages_ready`,
  `pages_failed` (core.yaml, Aarti); new queues and the task `ingestion.rich_pages`
  (celery-tasks.md, reviewed by Aarti).
- Retrieval (B20) only searches `active_version` and must handle a source whose pages appear
  one by one.
- docker-compose: `ingestion-worker` (fast queues) and `ingestion-rich-worker` (Docling). On
  an 8 GB laptop the rich worker is started only when needed.
- B16 depends on core's status change (Aarti) and adds the page table, chunk replacement by
  page and the progress reports.

- A version could stay `partially_ready` if a worker dies for good in the middle of pass 2
  (tasks are re-delivered after a restart, so this needs a real outage). B16 adds a check that
  finds such versions and sends the missing batches again.

## Open questions
- **Embedding model** (decision 0017, with B16): it also fixes the **vector size** of the
  `chunks` table, and B20 must embed questions with the same model and dimension. It must be
  multilingual (Hindi). Choice between a hosted API (fast, but document text leaves our
  servers: needs a DPA) and a small local multilingual model on CPU (private, but more memory
  in the worker). Decided with a small benchmark on our English/Hindi test set (quality,
  speed for the 1-minute target, memory).
- **Who reads the chunks for retrieval (B20)**, the open item of 0004: the chunks are in the
  `ingestion` schema, `active_version` is in core. Retrieval needs both in one query (or a
  copy of `active_version` next to the chunks). Decided when B16/B20 start.
- Production sizing: how many rich workers, and whether scans need Textract.

## Amendment (0018, 2026-12-14)
The B15 evaluation replaced Docling as the rich engine with Gemini (decision 0018). What
changes here:
- **Pass 2** reads the pages the strategy gives to the rich engine: with `rich_first`
  (production) every page, with `hybrid` the difficult ones (now also scans with a hidden OCR
  layer and pages mostly in a complex script). `revision` 2 = rich engine (Gemini) text.
- **Rich workers** no longer need 2-4 GB per job: Gemini runs at Google (~560 MB per worker),
  so several can run on a small server; Vertex AI quotas set the speed.
- **A page the rich engine cannot read** keeps its revision-1 chunks (or counts as failed);
  the batch is retried later before giving up. Statuses, counters, queues, the lock and the
  stuck-version check stay as decided above.
