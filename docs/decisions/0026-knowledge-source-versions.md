# 0026 - Knowledge source versions: acknowledgement and using an older version again

- **Status:** Accepted (Aarti, 2026-12-22); point 4 replaced by 0027 the same day; exact
  permissions to be reviewed with the manager
- **Date:** 2026-12-22
- **Applies to:** core-service (knowledge sources), dashboard (Knowledge page)
- **Builds on:** 0005 (RLS), 0008 (knowledge sources), 0013 (knowledge candidates),
  0014 (audit log), 0015 (fast-first: counters belong to the newest version), 0016 (roles)

## Context
A source keeps only its newest version: `created_by` is who added version 1, `approved_by`
who approved the newest one. The dashboard could not show who added version 3, what role
anyone had at that moment, or what an earlier version contained, and an older version could
not be brought back. The originals of every version are already kept
(`tenants/{t}/sources/{s}/originals/v{n}/...`); the worker only removes old chunks.

## Decision
1. **One record per version** in `knowledge_source_versions` (tenant-owned, Row-Level
   Security like every tenant table): what the version was (address, file, learned-answer
   text), who added it and when, and who approved or rejected it and when, with the reason.
2. **Names and roles are copied at that moment** (decision A). A later rename, role change or
   deactivation does not change the acknowledgement. An API key is recorded as "API key"
   without a role; a learned answer is added by "System" and reviewed by the person who
   approved the candidate.
3. **Older sources** get the record of their current version the first time they are
   touched (`versions.ensure_current`), without roles (not known). A migration cannot do
   this, because the tenants table is itself protected by RLS. Their earlier versions are
   not listed. The dashboard falls back to `created_by` / `approved_by` while the
   `version_*` fields are null.
4. **Using an older version again creates a NEW version** (decision B): same file (copied to
   `originals/v{new}/`) or address, status `pending`, counters reset, approval cleared. An
   owner or admin must approve it like any new upload; the chatbot keeps the version it uses
   until the new one is ready. Owner, admin and knowledge editor may start it (the same
   people who may add a new version). Audit: `knowledge_source.version_restored`.
5. **Preview** takes `?version=N` to show an older version's own file or address.
6. The ingestion worker's response has the same new fields (its contract schema extends
   `KnowledgeSource`); the worker ignores them.

## Consequences
- `KnowledgeSource` responses gain `version_added_by`, `version_added_at`, `version_review`,
  `version_reviewed_by`, `version_reviewed_at`.
- New endpoints: `GET /v1/knowledge-sources/{id}/versions` and
  `POST /v1/knowledge-sources/{id}/versions/{version}/restore` (dashboard users only).
- Restoring a document fails with 409 if its old file was removed from storage.
- Who may do what (restore, approve) will be reviewed with the manager; the roles live in
  the contract's `x-roles`, so a change there is checked by `test_roles.py`.
