# Celery task contracts

Background jobs go through **Celery** with **Redis** as the broker
(`CELERY_BROKER_URL`, Redis db 0). Like the OpenAPI files, this document is the contract:
the sender and the worker must use exactly these names and arguments. Changes go through a
PR reviewed by the other developer.

## Common rules
- Tasks are sent **by name**, always with the queue, so the sender does not import the
  worker's code:
  `celery_app.send_task("ingestion.ingest_source", kwargs={...}, queue="ingestion")`.
  Without `queue=` Celery uses its default queue `celery`, which no worker reads.
- Arguments are **keyword arguments** with JSON values only. UUIDs are sent as strings.
- Serializer: JSON.
- Queues (decision 0015):
  | Queue | Sent by | Tasks |
  |---|---|---|
  | `ingestion-priority` | core-service | `ingestion.ingest_source` for a tenant that has no source in status `ready` or `partially_ready` yet (first uploads) |
  | `ingestion` | core-service | `ingestion.ingest_source` (all other cases), `ingestion.delete_source`, `ingestion.purge_source`, `ingestion.delete_tenant_storage` |
  | `ingestion-rich` | ingestion-worker only | `ingestion.rich_pages` (pass 2, the rich engine: Gemini, decision 0018) |

  A task is always sent with its queue (`queue=`); the worker never moves a task between
  `ingestion-priority` and `ingestion`.
- Every task gets `tenant_id`. The worker runs the whole task inside
  `platform_common.tenancy.context.tenant_context(tenant_id)` and uses `internal_headers()`
  (service token with that tenant) when it calls core-service.
- Tasks must be **safe to run twice** (idempotent): Celery may deliver a task again after a
  worker restart.
- The sender sends the task only **after** its database transaction is committed
  (`transaction.on_commit`), so the worker never sees data that is not saved yet.

## `ingestion.ingest_source`
| | |
|---|---|
| Sent by | core-service (B13), on `POST /v1/knowledge-sources/{id}/approve` (also after a `new-version`) |
| Run by | ingestion-worker (B14, B15, B16) |
| Queue | `ingestion-priority` for a tenant's first uploads, otherwise `ingestion` (see Common rules) |

Arguments:
```json
{ "tenant_id": "uuid", "source_id": "uuid", "version": 2 }
```

What the worker does ("fast first, improve in the background", decision 0015):
1. `GET /internal/v1/knowledge-sources/{source_id}`. If the source's `version` is no longer
   `version`, or its status is `deleting`, stop (the task is outdated).
2. `PATCH /internal/v1/knowledge-sources/{source_id}/status` with
   `{version, status: "ingesting"}`.
3. **Pass 1 (fast):**
   - file: download, look at every page, read the pages with a text layer with the fast
     engine; DOCX completely;
   - url: crawl (B14); every web page is a page. PDF and DOCX files of the same website
     (decision 0025) are read like uploads, with the fast engine, up to the plan's
     `crawl.website_file_pages` pages per file; their pages are numbered after the web
     pages (a DOCX is one page), and each page's `url` is the file's address (PDF:
     `...#page=N`). A file that cannot be read is skipped; the other pages still count.
     Which page numbers belong to which file is saved with the crawl (`files.json`);
   - learned answer: the `content`.
   Chunk, embed and store those pages (B16, chunks with `revision` 1). If **at least one**
   page is now searchable, `PATCH .../status` with
   `{version, status: "partially_ready", chunk_count, pages_total, pages_ready, pages_failed}`.
   With 0 searchable pages (e.g. a PDF where every page is a scan) the source stays
   `ingesting` until the first rich batch makes a page searchable.
   DOCX and learned answers have no pages: they are done in this step and go straight to
   step 6, with `pages_total`, `pages_ready` and `pages_failed` = `null`.
4. **Pass 2 (background):** send `ingestion.rich_pages` in batches of 5 pages to queue
   `ingestion-rich`, for the pages the strategy gives to the rich engine (decision 0018):
   - `rich_first` ("Gemini first", the production setting): **every page** of the PDF;
   - `hybrid`: only the difficult pages (tables, columns, little or no text, a page-sized
     scan picture under the text, mostly a complex script such as Hindi).
   Without such pages (e.g. `hybrid` and a simple text PDF), go straight to step 6.
5. Each `ingestion.rich_pages` batch replaces the revision-1 chunks of its pages and sends
   `partially_ready` with the new counters (only once at least one page is searchable).
6. When every page is done (the last batch notices it): first
   `PATCH .../status` with `{version, status: "ready", chunk_count, pages_total, pages_ready, pages_failed}`,
   **then** remove the chunks of **all other versions** of the source (core only switches
   `active_version` when it receives `ready`; old chunks left over after a failed delete are
   harmless, because B20 only searches `active_version`, and the next run removes them).
   No page searchable at all, also after pass 2 (only possible before `partially_ready`):
   `{version, status: "failed", status_detail}`.
   Once a version is `partially_ready`, the worker never sends `failed`: the job always ends
   with `ready`, and unreadable pages are counted in `pages_failed`.

Page counters (decision 0015):
- `pages_ready` = pages that are **searchable** (pass-1 or pass-2 text). A page with pass-1
  text whose rich pass fails stays ready (it keeps its revision-1 chunks).
- `pages_failed` = pages with **no usable text** at all.
- A page only ever goes from "open" to ready or to failed, never back, so both counters only
  grow and `pages_ready + pages_failed <= pages_total` always holds.

Notes for core-service (B13):
- Status flow for the worker's updates: `ingesting -> partially_ready -> ready`, or
  `ingesting -> failed`. Accept the same status again (Celery can deliver a task twice after
  a worker restart). Never move backwards: `ingesting` after `partially_ready`, and
  `ingesting` or `partially_ready` after `ready`, are ignored (200, no change). `failed` after
  `partially_ready` is not sent by the worker; if it ever arrives, ignore it too, so pages
  that are already searchable stay searchable.
- `pages_total`, `pages_ready` and `pages_failed` come with `partially_ready` and `ready`
  (`null` for DOCX and learned answers, which have no pages; for websites: the number of
  crawled pages). Always `pages_ready + pages_failed <= pages_total`. Keep the highest
  `pages_ready` and `pages_failed` for a version (parallel batches report in any order).
- `active_version`: a first upload (no active version yet) activates its version at the
  first `partially_ready`; a re-upload becomes active only at `ready`, so the old version
  stays searchable until then and versions are never mixed.
- `status_detail` with `ready` may list pages that could not be read
  (e.g. "Pages 7 and 12 could not be read."); still a plain sentence for the client.
- `status_detail` for `failed` is a plain sentence written for the client
  (e.g. "The website could not be reached."); it never contains internal details.
- Until B16 is merged, a url or file source stays `ingesting` once its raw pages or
  extracted text are saved; B16 sends `partially_ready` and `ready`.
- File uploads are stored by core at `tenants/{tenant_id}/sources/{source_id}/originals/v{n}/{file}`;
  the worker only reads an `object_key` inside that source's `originals/` folder, through the
  S3 API (not `download_url`, see decision 0007).
- When core is unreachable, the worker retries for up to about 30 minutes. **Before**
  `partially_ready`, after the last try it reports `failed` (if core answers by then).
  **After** `partially_ready` it never sends `failed`: a missing progress or `ready` update is
  sent again by B16's check for versions stuck in `partially_ready`.
- `chunk_count` comes with `partially_ready` (growing) and with `ready`.

## `ingestion.rich_pages`
| | |
|---|---|
| Sent by | ingestion-worker (pass 1 of `ingestion.ingest_source`) |
| Run by | ingestion-worker, rich workers (Gemini; optional backup OCR Docling, decision 0018) |
| Queue | `ingestion-rich` |

Arguments:
```json
{ "tenant_id": "uuid", "source_id": "uuid", "version": 2, "pages": [3, 4, 5, 6, 7] }
```

What the worker does:
1. `GET /internal/v1/knowledge-sources/{source_id}`; stop if `version` is outdated or the
   status is `deleting`.
2. Read `pages` with the rich engine (file sources: the upload; url sources: the website's
   PDF files that hold those page numbers, decision 0025; the arguments stay the same), chunk, embed, and replace each page's revision-1
   chunks with revision-2 chunks (delete + insert in one transaction per page).
   Per page (decision 0018): a page the rich engine reads gets its text; a page it cannot
   read (service unavailable after the retries, empty or blocked answer) **keeps its
   revision-1 chunks** if it has them, or gets the backup OCR's text if switched on, or
   counts as failed. When the rich engine is unavailable, the batch is retried later
   (Celery retries with a growing pause) before pages are given up; it never fails the job.
3. Under the source's lock (see "Writing and deleting chunks" below) check that `version` is
   still the source's current version and the source is not deleted; then write the chunks,
   mark the pages done in the page table, and send the counters as in steps 5-6 of
   `ingestion.ingest_source` (the last open batch finishes the job).

Safe to run twice: replacing a page's chunks again gives the same result.

## Writing and deleting chunks (all ingestion tasks)
The `ingestion` schema keeps one row per source with its current version and whether it is
deleted. Every task that writes chunks, and `ingestion.delete_source`, takes the same
**per-source advisory lock** (`pg_advisory_xact_lock`) and checks that row before writing:
- a batch of an older version (e.g. v3 was uploaded while v2's pass 2 was running) stops
  without writing; v2's chunks are removed when v3 is `ready` ("all other versions");
- after `ingestion.delete_source` has marked the source deleted, no batch can write chunks
  for it any more, even if it passed its first check before the delete.
- a deleted source that is restored (decision 0034): **a job approved after the delete clears
  the deleted mark; jobs approved before it stay refused** (the worker keeps core's
  `deleted_at` with the mark and compares the job's `approved_at`).

## `ingestion.delete_source`
| | |
|---|---|
| Sent by | core-service (B13), when a delete request is approved (decision 0027) |
| Run by | ingestion-worker (B14/B16) |
| Queue | `ingestion` |

Arguments:
```json
{ "tenant_id": "uuid", "source_id": "uuid" }
```

What the worker does (decision 0034: the source can be restored for 30 days):
1. Under the source's lock: mark the source deleted in the `ingestion` schema and delete all
   chunks of the source (all versions); then delete the stored files made from it (crawled
   pages, extracted text, manifests) **but keep `originals/`** (uploaded documents).
2. `DELETE /internal/v1/knowledge-sources/{source_id}`: core marks it `deleted` (restorable).
   A `404` means it is already gone: treat it as success.

Safe to run twice.

## `ingestion.purge_source`
| | |
|---|---|
| Sent by | core-service's daily `python manage.py remove_deleted_sources` (decision 0034), for deleted sources whose restore time is over |
| Run by | ingestion-worker (B14/B16) |
| Queue | `ingestion` |

Arguments:
```json
{ "tenant_id": "uuid", "source_id": "uuid" }
```

What the worker does:
1. Ask core first: `GET /internal/v1/knowledge-sources/{source_id}`. Stop (nothing deleted)
   unless it is still `deleted` - a source restored in the meantime is never touched. The
   worker does not compare `removed_after` with its own clock: core sent the job only once it
   was due, and core's answer to step 3 is the final word. A `404` means it is already gone:
   success.
2. Under the source's lock: mark it deleted and delete any chunks left; delete **every**
   stored file of the source (everything under `.../sources/{source_id}/`, originals too).
3. `POST /internal/v1/knowledge-sources/{source_id}/purged`: core removes the row.
   `404`: already gone (success); `409`: core refused (log a warning, stop; the final word).

Safe to run twice.

## `ingestion.delete_tenant_storage`
| | |
|---|---|
| Sent by | core-service, when a client (tenant) is deleted. The endpoint for that does not exist yet; until it does, nothing sends this task. |
| Run by | ingestion-worker (B14 raw files, B16 chunks) |
| Queue | `ingestion` |

Arguments:
```json
{ "tenant_id": "uuid" }
```

What the worker does:
1. Delete all of the tenant's stored raw files (everything under `tenants/{tenant_id}/`).
2. `DETACH` and `DROP` the tenant's partition of the `chunks` table
   (see `docs/decisions/0004-chunk-storage.md`). A missing partition means it is already
   gone: treat it as success.

Safe to run twice: both steps skip what no longer exists.
