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
- Serializer: JSON. Queue: `ingestion` for all ingestion tasks.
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
| Queue | `ingestion` |

Arguments:
```json
{ "tenant_id": "uuid", "source_id": "uuid", "version": 2 }
```

What the worker does:
1. `GET /internal/v1/knowledge-sources/{source_id}`. If the source's `version` is no longer
   `version`, or its status is `deleting`, stop (the task is outdated).
2. `PATCH /internal/v1/knowledge-sources/{source_id}/status` with
   `{version, status: "ingesting"}`.
3. Crawl the URL (B14), download and extract the file (B15), or use `content` for a learned
   answer; then chunk, embed and store the chunks for this `version` (B16).
4. When the new version's chunks are stored, remove the previous version's chunks.
5. `PATCH .../status` with `{version, status: "ready", chunk_count}`, or on error
   `{version, status: "failed", status_detail}`.

Notes for core-service (B13):
- Celery can deliver the same job twice (after a worker restart). The worker then sends
  `ingesting` again for the same version: accept it (`ingesting` -> `ingesting`).
- `status_detail` for `failed` is a plain sentence written for the client
  (e.g. "The website could not be reached."); it never contains internal details.
- After B14/B15 a url or file source stays `ingesting` once its raw pages or extracted text
  are saved; B16 sets `ready`.
- File uploads are stored by core at `tenants/{tenant_id}/sources/{source_id}/originals/v{n}/{file}`;
  the worker only reads an `object_key` inside that source's `originals/` folder, through the
  S3 API (not `download_url`, see decision 0007).
- When core is unreachable, the worker retries for up to about 30 minutes; after the last
  try it reports `failed` (if core answers by then).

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
