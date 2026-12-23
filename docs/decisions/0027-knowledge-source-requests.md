# 0027 - Knowledge sources: approval requests with a reason (make an older version live, delete)

- **Status:** Accepted (Aarti, 2026-12-22); who may ask and approve will be reviewed with the
  manager
- **Date:** 2026-12-22
- **Applies to:** core-service (knowledge sources), ingestion worker (unchanged), dashboard
- **Replaces:** point 4 of 0026 ("using an older version again creates a new version")
- **Builds on:** 0005 (RLS), 0008 (knowledge sources), 0014 (audit log), 0015 (fast-first),
  0026 (version records)

## Context
Two actions changed what the chatbot knows without the approvers knowing why: going back to
an older version (0026 made it a new version) and deleting a source (immediate, and the row
disappeared). Owners and admins must see **why** before it happens, and a deleted source must
still show who asked, why and who approved.

## Decision
1. **Requests.** `knowledge_source_requests` (tenant-owned, RLS): kind (`restore` with a
   version, or `delete`), a required reason, who asked (name and role at that moment) and when,
   state (`pending`, `approved`, `rejected`), who decided (name and role) and when, and the
   rejection reason. At most one request per source waits at a time; while one waits, no new
   version can be started.
2. **Endpoints.** `POST /v1/knowledge-sources/{id}/requests` (owner, admin, knowledge editor);
   `POST .../requests/{request_id}/approve` and `.../reject` (owner, admin; rejecting needs a
   reason). `DELETE /v1/knowledge-sources/{id}` is removed. The newest request is in every
   source response as `last_request`.
3. **Make an older version live (approved).** The source goes back to that version's number
   with its own stored file or address and status `approved`, and the worker reads it again
   (no second approval: it was approved when the request was). The chatbot keeps the live
   version until it is ready; then the other versions' chunks are removed as always. No new
   version number is made. A later new version is numbered after the highest ever.
4. **Delete (approved).** `deleting`, then the worker removes chunks and files and calls the
   internal DELETE, which now keeps the row with status `deleted` (no active version). Deleted
   sources stay in the list (Status filter "Deleted"); their history stays readable; nothing
   else can be done with them.
5. **Audit:** `knowledge_source.change_requested`, `knowledge_source.change_rejected`,
   `knowledge_source.version_restored`, `knowledge_source.deleted`.

## Consequences
- The worker is unchanged (it re-reads a version by the number it is sent).
- A document version whose stored file is gone cannot be requested (409).
- Deleted rows are never removed for now; a clean-up can be added later.
- The notification bell will count waiting requests for owners and admins.
