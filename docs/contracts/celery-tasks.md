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
  | `ingestion` | core-service | `ingestion.ingest_source` (all other cases), `ingestion.delete_source`, `ingestion.delete_tenant_storage` |
  | `ingestion-rich` | ingestion-worker only | `ingestion.rich_pages` (pass 2, Docling) |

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
   - url: crawl (B14); every web page is a page;
   - learned answer: the `content`.
   Chunk, embed and store those pages (B16, chunks with `revision` 1), then
   `PATCH .../status` with `{version, status: "partially_ready", pages_total, pages_ready, pages_failed}`.
   DOCX and learned answers have no pages: they are done in this step and go straight to
   step 6, with `pages_total`, `pages_ready` and `pages_failed` = `null`.
4. **Pass 2 (background), only if there are difficult pages** (tables, columns, little or no
   text): send `ingestion.rich_pages` in batches of 5 pages to queue `ingestion-rich`.
   Without difficult pages, go straight to step 6.
5. Each `ingestion.rich_pages` batch replaces the revision-1 chunks of its pages and sends
   `partially_ready` with the new counters.
6. When every page is done (the last batch notices it): remove the previous version's
   chunks, then `PATCH .../status` with `{version, status: "ready", chunk_count, pages_total, pages_ready, pages_failed}`.
   Nothing readable at all (only possible before `partially_ready`):
   `{version, status: "failed", status_detail}`.
   Once a version is `partially_ready`, the worker never sends `failed`: pages that cannot be
   read in pass 2 (also after the last retry) keep their revision-1 chunks if they had any,
   are counted in `pages_failed`, and the job still ends with `ready`.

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
- When core is unreachable, the worker retries for up to about 30 minutes; after the last
  try it reports `failed` (if core answers by then).

## `ingestion.rich_pages`
| | |
|---|---|
| Sent by | ingestion-worker (pass 1 of `ingestion.ingest_source`) |
| Run by | ingestion-worker, rich workers (Docling) |
| Queue | `ingestion-rich` |

Arguments:
```json
{ "tenant_id": "uuid", "source_id": "uuid", "version": 2, "pages": [3, 4, 5, 6, 7] }
```

What the worker does:
1. `GET /internal/v1/knowledge-sources/{source_id}`; stop if `version` is outdated or the
   status is `deleting`.
2. Read `pages` with the rich engine, chunk, embed, and replace each page's revision-1
   chunks with revision-2 chunks (delete + insert in one transaction per page).
3. Mark the pages done (page table in the `ingestion` schema) and send `partially_ready` with
   the counters; if this was the last open batch, finish as in step 6 of
   `ingestion.ingest_source`.

Safe to run twice: replacing a page's chunks again gives the same result.

## `ingestion.delete_source`
| | |
|---|---|
| Sent by | core-service (B13), on `DELETE /v1/knowledge-sources/{id}` |
| Run by | ingestion-worker (B14/B16) |
| Queue | `ingestion` |

Arguments:
```json
{ "tenant_id": "uuid", "source_id": "uuid" }
```

What the worker does:
1. Delete the stored raw files and all chunks of the source (all versions).
2. `DELETE /internal/v1/knowledge-sources/{source_id}`, so core removes the row.
   A `404` means it is already gone: treat it as success.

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
