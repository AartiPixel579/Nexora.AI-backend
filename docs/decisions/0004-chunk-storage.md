# 0004 - Chunk storage: one table partitioned by tenant

- **Status:** Accepted
- **Date:** 2026-12-04
- **Amended:** 2026-12-15, retrieval by chat-service and keyword search (points 10-13, agreed
  by Aarti and Kiran)
- **Decided by:** Aarti (design), Kiran (details 7-9, agreed by Aarti)
- **Applies to:** B09 (RLS check helper), B14 (raw files), B16 (chunks), B20 (retrieval)

## Context
The knowledge base of every client is split into chunks with vector embeddings (pgvector).
Chunks of one client must never be found by another client, searches must stay fast per
client, and deleting a client must remove all of their data cleanly.

## Decision
1. **One table `chunks`, partitioned by client:** `PARTITION BY LIST (tenant_id)`, one
   partition per tenant, each with its own HNSW vector index. **RLS stays on (forced)** as the
   second layer.
2. **Partitions are created lazily by the ingestion worker**, right before the first chunks of
   a tenant are written: `CREATE TABLE IF NOT EXISTS ... PARTITION OF chunks FOR VALUES IN
   ('<tenant_id>')`. core-service does not reach into the `ingestion` schema at signup.
3. **No DEFAULT partition:** writing chunks for an unknown tenant fails loudly instead of
   landing in a shared bucket.
4. **The primary key includes the partition key:** `PRIMARY KEY (tenant_id, id)`.
5. **Deleting a client** = `DETACH` + `DROP` of its partition, in the Celery task
   `ingestion.delete_tenant_storage {tenant_id}` (`docs/contracts/celery-tasks.md`), which
   also deletes the tenant's raw files.
6. **Raw SQL:** Django cannot create partitioned tables, so the table is created with
   `RunSQL` in a migration and the partitions with SQL in the worker.
7. **RLS on every partition, not only on the parent:** a policy on the parent only applies to
   queries through the parent; a query on `chunks_<tenant>` directly uses that partition's own
   settings. Every partition gets `ENABLE` + `FORCE ROW LEVEL SECURITY` + the same `tenant_id`
   policy. B09's `find_tables_without_rls()` checks the schema it runs in, so the ingestion
   tests (B16) call it for the `ingestion` schema after creating a test partition
   (0005, rule 3).
8. **No race when two workers start the same tenant:** creating the partition runs under a
   per-tenant `pg_advisory_xact_lock`, because `CREATE TABLE IF NOT EXISTS` alone can still
   fail when two sessions create the same table at the same moment.
9. **Safe SQL:** the tenant ID is validated as a UUID and the statements are built with
   psycopg's `sql.Identifier` / `sql.Literal`, never by pasting text into SQL.

10. **B20 (chat-service) reads `ingestion.chunks` directly**, with its own read-only role
    `nexora_chat_reader`: `LOGIN`, `NOSUPERUSER`, `NOBYPASSRLS`, `NOCREATEROLE`, `NOINHERIT`, and
    only `SELECT` on `ingestion.chunks` (not on raw pages or the page table). Calling the
    worker would add a hop to every question. RLS is forced on `chunks` and every partition;
    the chat role sets the tenant the same way as core (`tenant_transaction`).
    - The role is created by `docker/postgres/init/02-chat-role.sh` (the app role
      `nexora_app` is `NOCREATEROLE`, so a migration cannot create it), with
      `CHAT_DB_USER` / `CHAT_DB_PASSWORD` from `.env` (empty in `.env.example`, never
      committed); in production by the server setup. `SELECT` on `ingestion.chunks` is
      granted by B16's migration, on `core.knowledge_active_versions` by core's migration,
      each when the role exists; B16's migration also grants the view if it exists, and the
      role script grants both if they exist, so the order does not matter.
11. **Active versions:** core adds the view `knowledge_active_versions`
    (`tenant_id, source_id, active_version`; every source with an active version, except
    `deleting`; `SELECT` for the chat role). B20 joins the chunks to it in one query, so it
    never shows an old version or a source being deleted. A source whose new version is
    still pending, being read, rejected or failed keeps its row: the chatbot answers from the
    previous version meanwhile (0015). It is a plain view owned by `nexora_app`, not
    `security_invoker`: `knowledge_sources` has `FORCE ROW LEVEL SECURITY`, so the tenant
    filter applies through the view too, and the chat role needs no access to
    `knowledge_sources` itself (amended 2026-12-16, core's migration
    `knowledge/0004_active_versions_view`).
12. **One revision per page:** for one source, version and page only one revision exists at a
    time (pass 2 replaces revision 1 with revision 2 in one transaction, 0015), so B20 does
    not filter on `revision`. Two versions can exist side by side until the new one is
    `ready`: the active-version view decides.
13. **Keyword search too:** `chunks` has a generated `tsvector` column (`simple`
    configuration, for all languages) with a GIN index, next to the HNSW index, for B20's
    keyword + vector search (prices, numbers and product codes, see 0017's benchmark).
    Columns B20 uses: `tenant_id, source_id, version, page_number, revision, url, text,
    embedding vector(768), embedding_model`.

## To check at the start of B16
- The HNSW index is planned **once on the parent** (`CREATE INDEX ... ON chunks USING hnsw`):
  PostgreSQL then builds it on every new partition automatically, so the worker only creates
  the partition. Confirm this works with pgvector 0.8.0; if not, the worker also creates the
  index per partition.

## Open
- **Who sends `ingestion.delete_tenant_storage`**: core-service when a tenant is deleted; the
  endpoint for deleting a tenant is not in the contract yet.

## Consequences
- Searches only touch one tenant's partition and index (partition pruning by `tenant_id`).
- Creating a partition briefly locks the `chunks` table; this happens once per tenant, at
  their first ingestion.
- B16 owns the migration (including the full-text column and the chat role's `SELECT`) and
  the worker's partition code; B16's tests run B09's RLS check on
  the `ingestion` schema, including a test partition.
