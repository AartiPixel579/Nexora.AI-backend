"""The chunks table (B16 - Kiran; decision 0004, amended 2026-12-15).

One table partitioned by tenant (no DEFAULT partition: unknown tenants fail loudly). The
worker creates each tenant's partition before its first chunks (ingestion/chunk_store.py).
Indexes are created once on the parent; PostgreSQL adds them to every new partition:
- HNSW (cosine) on the 768-dimension Gemini embeddings (decision 0017)
- GIN on a generated full-text column (`simple` configuration: no stemming, so it works for
  every language) for B20's keyword + vector search (prices, numbers, product codes)
Row-Level Security is forced on the parent and on every partition. chat-service's read-only
role gets SELECT on this table (and core's knowledge_active_versions view) only (B20).
"""

from django.db import migrations

from platform_common.tenancy.db import rls_sql

CHUNKS_SQL = """
CREATE TABLE chunks (
    id              uuid        NOT NULL DEFAULT gen_random_uuid(),
    tenant_id       uuid        NOT NULL,
    source_id       uuid        NOT NULL,
    version         integer     NOT NULL CHECK (version >= 1),
    page_number     integer     NULL CHECK (page_number >= 1),
    revision        smallint    NOT NULL DEFAULT 1 CHECK (revision IN (1, 2)),
    chunk_index     integer     NOT NULL CHECK (chunk_index >= 0),
    url             text        NULL,
    section         text[]      NOT NULL DEFAULT '{}',
    text            text        NOT NULL CHECK (text <> ''),
    embedding       vector(768) NOT NULL,
    embedding_model text        NOT NULL,
    text_search     tsvector    GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE NULLS NOT DISTINCT (tenant_id, source_id, version, page_number, chunk_index)
) PARTITION BY LIST (tenant_id);

CREATE INDEX chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_text_search_gin ON chunks USING gin (text_search);
CREATE INDEX chunks_source ON chunks (tenant_id, source_id, version);
"""

RLS_FORWARD, RLS_REVERSE = rls_sql("chunks")


def grant_to_chat_role(apps, schema_editor):
    """SELECT for chat-service's read-only role on chunks, and on core's active-version view
    if core's migration already created it (either order works, decision 0004)."""
    from ingestion.chunk_store import grant_chat_reader

    grant_chat_reader(schema_editor.connection)


class Migration(migrations.Migration):
    initial = True
    dependencies = []

    operations = [
        migrations.RunSQL(CHUNKS_SQL, "DROP TABLE IF EXISTS chunks CASCADE;"),
        migrations.RunSQL(RLS_FORWARD, RLS_REVERSE),
        migrations.RunPython(grant_to_chat_role, migrations.RunPython.noop),
    ]
