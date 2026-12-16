"""Writing and deleting chunks in Postgres (B16 - Kiran; decision 0004).

    store = ChunkStore()
    store.replace_page(tenant_id, source_id, version, page_number, chunks, revision=1, url=...)
    store.count(tenant_id, source_id, version)
    store.delete_source(tenant_id, source_id, keep_version=3)   # all other versions
    store.drop_tenant(tenant_id)                                # ingestion.delete_tenant_storage

Per-source state (contract "Writing and deleting chunks"): start_version() records which
version a job works on; replace_page() writes only while that version is still the current
one and the source is not deleted; mark_deleted() stops every later write. All of them take
the same per-source advisory lock.

Every call runs as the tenant in one transaction (platform_common's tenant_transaction), so
Row-Level Security applies to the worker too. A tenant's partition is created right before
its first chunks, under a per-tenant advisory lock (two workers can start the same tenant),
with RLS enabled and forced on the partition itself (decision 0004, points 2, 7, 8).

Replacing a page's chunks is one transaction: readers see the old chunks or the new ones,
never both and never none, so only one revision per page exists (0004, point 12).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from django.db import connection, transaction

from platform_common.tenancy.db import rls_sql, tenant_transaction

DIMENSIONS = 768
PARENT = "chunks"


@dataclass(frozen=True)
class StoredChunk:
    """One chunk ready to store: its text, where it sits, and its embedding."""

    chunk_index: int
    text: str
    embedding: Sequence[float]
    section: tuple[str, ...] = field(default_factory=tuple)


# What chat-service's read-only role may read (decision 0004, points 10-11)
CHAT_READER_RELATIONS = ("ingestion.chunks", "core.knowledge_active_versions")


def grant_chat_reader(db=None) -> list[str]:
    """GRANT SELECT to chat-service's role (settings.CHAT_DB_USER) on the relations above that
    exist, if the role exists. Returns what was granted. Run by the migration; safe to repeat.
    The role script and core's migration grant the same, so the order does not matter."""
    from django.conf import settings

    db = db or connection
    role = settings.CHAT_DB_USER
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role):
        raise ValueError(f"CHAT_DB_USER must be a simple lowercase name, got {role!r}")
    granted = []
    with db.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [role])
        if cursor.fetchone() is None:
            return granted
        for relation in CHAT_READER_RELATIONS:
            cursor.execute("SELECT to_regclass(%s) IS NOT NULL", [relation])
            if cursor.fetchone()[0]:
                cursor.execute(f'GRANT SELECT ON {relation} TO "{role}"')
                granted.append(relation)
    return granted


def partition_name(tenant_id: uuid.UUID | str) -> str:
    """chunks_<32 hex digits>: a valid, fixed-length name built only from the UUID."""
    return f"{PARENT}_{uuid.UUID(str(tenant_id)).hex}"


def _vector(values: Sequence[float]) -> str:
    if len(values) != DIMENSIONS:
        raise ValueError(f"An embedding must have {DIMENSIONS} values, got {len(values)}.")
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _lock(cursor, tenant_id: uuid.UUID) -> None:
    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"chunks:{tenant_id}"])


def _lock_source(cursor, source_id) -> None:
    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [f"source:{source_id}"])


def _state(cursor, tenant_id, source_id) -> tuple[int, bool] | None:
    cursor.execute(
        "SELECT version, deleted FROM source_state WHERE tenant_id = %s AND source_id = %s",
        [str(tenant_id), str(source_id)],
    )
    return cursor.fetchone()


class ChunkStore:
    # ------------------------------------------------------------- source state
    def start_version(self, tenant_id, source_id, version: int) -> bool:
        """Record that a job works on `version`. False: the source was deleted, or a newer
        version already started (this job is outdated and must not write)."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            _lock_source(cursor, source_id)
            state = _state(cursor, tenant_id, source_id)
            if state is not None and (state[1] or state[0] > version):
                return False
            cursor.execute(
                "INSERT INTO source_state (tenant_id, source_id, version) VALUES (%s, %s, %s)"
                " ON CONFLICT (tenant_id, source_id) DO UPDATE"
                " SET version = EXCLUDED.version, updated_at = now()",
                [str(tenant_id), str(source_id), version],
            )
            return True

    def mark_deleted(self, tenant_id, source_id) -> int:
        """ingestion.delete_source, step 1: no job can write chunks for this source any more;
        its chunks (all versions) are deleted. Returns how many chunks were deleted."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            _lock_source(cursor, source_id)
            cursor.execute(
                "INSERT INTO source_state (tenant_id, source_id, version, deleted)"
                " VALUES (%s, %s, 1, true) ON CONFLICT (tenant_id, source_id) DO UPDATE"
                " SET deleted = true, updated_at = now()",
                [str(tenant_id), str(source_id)],
            )
            if not self._partition_exists(cursor, tenant_id):
                return 0
            cursor.execute(
                "DELETE FROM chunks WHERE tenant_id = %s AND source_id = %s",
                [str(tenant_id), str(source_id)],
            )
            return cursor.rowcount

    # ------------------------------------------------------------------- chunks
    def replace_page(
        self,
        tenant_id: uuid.UUID | str,
        source_id: uuid.UUID | str,
        version: int,
        page_number: int | None,
        chunks: Sequence[StoredChunk],
        *,
        embedding_model: str,
        revision: int = 1,
        url: str | None = None,
    ) -> int:
        """Replace the chunks of one page (or of a whole DOCX / learned answer when
        page_number is None) in one transaction. Returns how many were written, or None when
        `version` is no longer current or the source was deleted (nothing written)."""
        tenant_id = uuid.UUID(str(tenant_id))
        rows = [
            (
                str(tenant_id), str(source_id), version, page_number, revision, chunk.chunk_index,
                url, list(chunk.section), chunk.text, _vector(chunk.embedding), embedding_model,
            )  # fmt: skip
            for chunk in chunks
            if chunk.text.strip()
        ]
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            _lock_source(cursor, source_id)
            if _state(cursor, tenant_id, source_id) != (version, False):
                return None
            self._ensure_partition(cursor, tenant_id)
            cursor.execute(
                "DELETE FROM chunks WHERE tenant_id = %s AND source_id = %s AND version = %s"
                " AND page_number IS NOT DISTINCT FROM %s",
                [str(tenant_id), str(source_id), version, page_number],
            )
            if rows:
                cursor.executemany(
                    "INSERT INTO chunks (tenant_id, source_id, version, page_number, revision,"
                    " chunk_index, url, section, text, embedding, embedding_model)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)",
                    rows,
                )
        return len(rows)

    def count(self, tenant_id: uuid.UUID | str, source_id: uuid.UUID | str, version: int) -> int:
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM chunks WHERE tenant_id = %s AND source_id = %s"
                " AND version = %s",
                [str(tenant_id), str(source_id), version],
            )
            return cursor.fetchone()[0]

    def delete_source(
        self,
        tenant_id: uuid.UUID | str,
        source_id: uuid.UUID | str,
        *,
        keep_version: int | None = None,
    ) -> int:
        """Delete a source's chunks: all versions, or all except `keep_version` (after a new
        version is ready, celery-tasks.md). Returns how many were deleted."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            _lock_source(cursor, source_id)
            if not self._partition_exists(cursor, tenant_id):
                return 0
            cursor.execute(
                "DELETE FROM chunks WHERE tenant_id = %s AND source_id = %s"
                " AND version IS DISTINCT FROM %s",
                [str(tenant_id), str(source_id), keep_version],
            )
            return cursor.rowcount

    def drop_tenant(self, tenant_id: uuid.UUID | str) -> bool:
        """DETACH + DROP the tenant's partition and remove its source rows
        (ingestion.delete_tenant_storage). Returns False when there was no partition. Safe to
        run again."""
        tenant_id = uuid.UUID(str(tenant_id))
        name = partition_name(tenant_id)
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            cursor.execute("DELETE FROM source_state WHERE tenant_id = %s", [str(tenant_id)])
        with transaction.atomic(), connection.cursor() as cursor:
            _lock(cursor, tenant_id)
            if not self._partition_exists(cursor, tenant_id):
                return False
            cursor.execute(f"ALTER TABLE {PARENT} DETACH PARTITION {name}")
            cursor.execute(f"DROP TABLE {name}")
            return True

    # ------------------------------------------------------------------ partitions
    def _partition_exists(self, cursor, tenant_id: uuid.UUID | str) -> bool:
        cursor.execute(
            "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = current_schema() AND c.relname = %s",
            [partition_name(tenant_id)],
        )
        return cursor.fetchone() is not None

    def _ensure_partition(self, cursor, tenant_id: uuid.UUID) -> None:
        """Create the tenant's partition with RLS, once (decision 0004, points 2, 7, 8, 9)."""
        _lock(cursor, tenant_id)
        if self._partition_exists(cursor, tenant_id):
            return
        name = partition_name(tenant_id)  # only hex digits from a parsed UUID: safe SQL
        cursor.execute(f"CREATE TABLE {name} PARTITION OF {PARENT} FOR VALUES IN ('{tenant_id}')")
        forward, _ = rls_sql(name)
        cursor.execute(forward)
