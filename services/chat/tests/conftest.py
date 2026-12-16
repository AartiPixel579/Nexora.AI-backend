"""Shared test helpers for chat-service.

Retrieval (B20) reads two relations other services own: ingestion.chunks (the worker's
migration ingestion/0001_chunks.py) and core.knowledge_active_versions (core's migration
knowledge/0004_active_versions_view.py). They do not exist in chat-service's test database,
so the tests create look-alikes once per run, with Row-Level Security like the real ones:
the same chunk columns, the generated full-text column and the indexes (one table without
tenant partitions; the view as a plain table). Keep the columns in step with those
migrations.
"""

from __future__ import annotations

import math
import uuid

import pytest
from django.conf import settings
from django.db import connection

from platform_common.tenancy.db import rls_sql, tenant_transaction
from retrieval.embedder import DIMENSIONS, LABEL

CHAT_ROLE = settings.DATABASES["knowledge"]["USER"]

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
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_text_search_gin ON chunks USING gin (text_search);
"""

ACTIVE_VERSIONS_SQL = """
CREATE TABLE knowledge_active_versions (
    tenant_id      uuid    NOT NULL,
    source_id      uuid    NOT NULL,
    active_version integer NOT NULL,
    PRIMARY KEY (tenant_id, source_id)
);
"""


def _create(cursor, schema: str, table_sql: str, table: str) -> None:
    cursor.execute(f"SET search_path TO {schema}, public")
    cursor.execute(table_sql)
    cursor.execute(rls_sql(table)[0])
    # Like the real migrations: SELECT for chat-service's read-only role, if it exists
    cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [CHAT_ROLE])
    if cursor.fetchone() is not None:
        cursor.execute(f'GRANT SELECT ON {schema}.{table} TO "{CHAT_ROLE}"')


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    """The test database, plus the two relations retrieval reads (see the module doc)."""
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        _create(cursor, "ingestion", CHUNKS_SQL, "chunks")
        _create(cursor, "core", ACTIVE_VERSIONS_SQL, "knowledge_active_versions")
        cursor.execute("RESET search_path")


@pytest.fixture
def knowledge(transactional_db, django_db_blocker):
    """For retrieval tests: chunks are COMMITTED, because search() reads them over its own
    connection as chat-service's read-only role (as in production). Emptied afterwards."""
    yield
    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE ingestion.chunks, core.knowledge_active_versions")


# ---------------------------------------------------------------------
# Knowledge helpers
# ---------------------------------------------------------------------
def vector(*weights: tuple[int, float]) -> list[float]:
    """A unit vector with the given (dimension, weight) pairs, e.g. vector((0, 1), (1, 0.2))."""
    values = [0.0] * DIMENSIONS
    for dimension, weight in weights:
        values[dimension] = weight
    length = math.sqrt(sum(v * v for v in values))
    return [v / length for v in values]


def topic(number: int) -> list[float]:
    """A vector for one 'meaning'; different topics are 90 degrees apart (similarity 0)."""
    return vector((number, 1.0))


def add_chunk(
    tenant_id,
    text: str,
    embedding: list[float],
    *,
    source_id=None,
    version: int = 1,
    page_number: int | None = 1,
    chunk_index: int = 0,
    url: str | None = None,
    section: list[str] | None = None,
    model: str = LABEL,
) -> uuid.UUID:
    """Store one chunk as the worker would (RLS: as its tenant). Returns the chunk id."""
    from retrieval.search import to_pgvector

    with tenant_transaction(tenant_id), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO ingestion.chunks (tenant_id, source_id, version, page_number,"
            " chunk_index, url, section, text, embedding, embedding_model)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s) RETURNING id",
            [
                str(tenant_id),
                str(source_id or uuid.uuid4()),
                version,
                page_number,
                chunk_index,
                url,
                section or [],
                text,
                to_pgvector(embedding),
                model,
            ],
        )
        return cursor.fetchone()[0]


def activate(tenant_id, source_id, version: int = 1) -> None:
    """What core's view would show: the chatbot answers from this version of the source."""
    with tenant_transaction(tenant_id), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO core.knowledge_active_versions (tenant_id, source_id, active_version)"
            " VALUES (%s, %s, %s) ON CONFLICT (tenant_id, source_id)"
            " DO UPDATE SET active_version = EXCLUDED.active_version",
            [str(tenant_id), str(source_id), version],
        )


class FakeEmbedder:
    """Returns the vector the test chose for each question; records what it was asked."""

    label = LABEL

    def __init__(self, vectors: dict[str, list[float]] | None = None, default=None):
        self.vectors = vectors or {}
        self.default = default
        self.asked: list[str] = []

    def embed_question(self, question: str) -> list[float]:
        self.asked.append(question)
        if question in self.vectors:
            return self.vectors[question]
        if self.default is None:
            raise AssertionError(f"No test vector for {question!r}")
        return self.default
