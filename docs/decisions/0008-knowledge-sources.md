# 0008 - Knowledge sources: uploads, approval and jobs (B13)

Status: accepted
Date: 2026-12-07

## Context
Clients give their chatbot knowledge as websites and documents. Nothing may be read
before an owner or admin approves it. Documents can be large, and the ingestion worker
(B14-B16) runs in another container. The API is fixed by `docs/openapi/core.yaml`, the jobs
by `docs/contracts/celery-tasks.md`.

## Decision
1. **Table `knowledge_sources`** in core-service, with `tenant_id` and Row-Level Security
   (decision 0005). `version` = the newest version (being reviewed or ingested);
   `active_version` = the one the chatbot answers from (null until the first is ready).
2. **Approval is enforced in two places.** Only `approve` sends `ingestion.ingest_source`,
   and the internal status endpoint only lets the worker move a source on from `approved`
   or `ingesting`: a `pending` or `rejected` source can never become `ingesting` or `ready`.
   Updates about an older `version` get `409` (the worker then stops).
3. **Jobs are sent after the commit** (`transaction.on_commit`, by name, queue `ingestion`).
   If Redis is down at that moment the request still succeeds and the error is logged; the
   source then stays `approved` without a job. Follow-up (later task): a periodic check that
   re-queues sources stuck in `approved`.
4. **Uploads go straight to file storage** with a pre-signed `PUT` URL (15 minutes). The
   signature includes the announced `Content-Type` and size, so a different file is refused
   by storage itself. Only PDF and .docx, at most 25 MB.
5. **Storage layout** (same `tenants/{tenant_id}/` root as the worker, so deleting a source or
   a client removes everything):
   - `tenants/{tenant_id}/uploads/{upload_id}/{file_name}`: where an upload lands.
   - `tenants/{tenant_id}/sources/{source_id}/originals/v{version}/{file_name}`: the document of
     each version, copied there when the source (or new version) is created; the upload is
     then removed. Outside `v{version}/`, so the worker's per-version clean-up never touches it.
   Uploads that are never used are removed by a storage lifecycle rule (deployment task).
6. **Checks when a document is added:** the key must be under the caller's own tenant's
   `uploads/` (another tenant's key answers "does not exist"), the file must exist, have an
   allowed type, be within the size limit and start with the right bytes (`%PDF-` / ZIP).
7. **Internal endpoints** accept only a service token from `ingestion-worker` that carries a
   tenant; that tenant becomes the current tenant (RLS). Dashboard logins are not accepted.
   The worker's `download_url` is signed for the internal storage address.
8. **Crawl limits:** until tenant settings exist (B12), the internal endpoint returns the
   defaults (200 pages, depth 10).
9. API keys (`secretApiKey` in the contract) are added to these endpoints in B11.

## Consequences
- New libraries in core-service: `celery`, `redis`, `boto3` (the worker's versions).
- core-service waits for SeaweedFS in docker-compose; its tests use the real SeaweedFS.
- B15 (documents) reads the file via `download_url` / `object_key` from the internal GET.
