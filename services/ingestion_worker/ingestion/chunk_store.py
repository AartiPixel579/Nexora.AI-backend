"""Writing and deleting chunks in Postgres (B16 - Kiran; decision 0004).

    store = ChunkStore()
    store.replace_page(tenant_id, source_id, version, page_number, chunks, revision=1, url=...)
    store.count(tenant_id, source_id, version)
    store.delete_source(tenant_id, source_id, keep_version=3)   # all other versions
    store.drop_tenant(tenant_id)                                # ingestion.delete_tenant_storage

    # fast-first (decision 0015): which pages are searchable, which wait for the rich pass
    store.record_pages(tenant_id, source_id, version, [PageUpdate(3, searchable=True,
                                                                  rich_pending=True)])
    store.progress(tenant_id, source_id, version)

Per-source state (contract "Writing and deleting chunks"): start_version() records which
version a job works on; replace_page() writes only while that version is still the current
one and the source is not deleted; mark_deleted() stops every later write.
Which job may start is decided by core's approval time (approved_at), not by the version
number, because numbers can go down ("make an older version live", 0027) and a deleted
source can be restored (0034): a job approved earlier than the last started one is late and
refused; after a delete only a job approved after the delete starts (and clears the mark).
Without approval times (older rows or callers) the version numbers decide, as before. record_pages()
keeps the page table (0015): it returns the counters for core and says, exactly once per
version, that the last open page is done. All of them take the same per-source advisory lock.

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
from dataclasses import dataclass, field, replace
from datetime import datetime

from django.db import connection, transaction

from platform_common.tenancy.db import rls_sql, tenant_transaction

DIMENSIONS = 768
PARENT = "chunks"
PARTITION = re.compile(PARENT + r"_[0-9a-f]{32}")


@dataclass(frozen=True)
class StoredChunk:
    """One chunk ready to store: its text, where it sits, and its embedding."""

    chunk_index: int
    text: str
    embedding: Sequence[float]
    section: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class PageUpdate:
    """What a pass knows about one page.

    searchable:   the page has chunks now (from this pass or an earlier one)
    rich_pending: an ingestion.rich_pages batch will still read the page
    """

    page_number: int
    searchable: bool
    rich_pending: bool = False


@dataclass(frozen=True)
class Progress:
    """The page counters of one version, as sent to core (celery-tasks.md)."""

    pages_total: int
    pages_ready: int
    pages_failed: int
    pages_pending: int  # still waiting for the rich pass
    chunk_count: int
    finished: bool  # record_pages(): True only for the call that closed the last page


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


@dataclass(frozen=True)
class _Started:
    version: int
    deleted: bool
    approved_at: datetime | None
    deleted_at: datetime | None


def _started(cursor, tenant_id, source_id) -> _Started | None:
    cursor.execute(
        "SELECT version, deleted, approved_at, deleted_at FROM source_state"
        " WHERE tenant_id = %s AND source_id = %s",
        [str(tenant_id), str(source_id)],
    )
    row = cursor.fetchone()
    return _Started(*row) if row else None


def may_start(state: _Started | None, version: int, approved_at: datetime | None) -> bool:
    """May a job for `version`, approved at `approved_at`, start (see the module docstring)?"""
    if state is None:
        return True
    if state.deleted:
        # Only a job approved after the delete: an approved restore (0034)
        return (
            approved_at is not None
            and state.deleted_at is not None
            and approved_at > state.deleted_at
        )
    if approved_at is not None and state.approved_at is not None:
        if approved_at != state.approved_at:
            return approved_at > state.approved_at
        return version == state.version  # the same approval is always the same version
    if approved_at is not None:
        # A row from before approval times: core has just confirmed this version is current
        # (ingest_source asks core first), so it starts, also with a lower number (0027)
        return True
    return version >= state.version  # callers without approval times: version numbers


class ChunkStore:
    # ------------------------------------------------------------- source state
    def start_version(
        self, tenant_id, source_id, version: int, approved_at: datetime | None = None
    ) -> bool:
        """Record that a job works on `version` (approved by core at `approved_at`). False:
        the job is late (a later approval already started, or it was approved before the
        source was deleted) and must not write. A job approved after a delete clears the
        deleted mark (a restore, decision 0034)."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            _lock_source(cursor, source_id)
            if not may_start(_started(cursor, tenant_id, source_id), version, approved_at):
                return False
            cursor.execute(
                "INSERT INTO source_state (tenant_id, source_id, version, approved_at)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, source_id) DO UPDATE"
                " SET version = EXCLUDED.version, approved_at = EXCLUDED.approved_at,"
                " deleted = false, deleted_at = NULL, updated_at = now()",
                [str(tenant_id), str(source_id), version, approved_at],
            )
            return True

    def mark_deleted(self, tenant_id, source_id, deleted_at: datetime | None = None) -> int:
        """ingestion.delete_source, step 1: no job can write chunks for this source any more;
        its chunks (all versions) are deleted. Returns how many chunks were deleted.
        `deleted_at`: core's time of the approved delete; only a job approved after it may
        start again (a restore). Without it: now (nothing approved earlier can start)."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            _lock_source(cursor, source_id)
            cursor.execute(
                "INSERT INTO source_state (tenant_id, source_id, version, deleted, deleted_at)"
                " VALUES (%s, %s, 1, true, COALESCE(%s, now()))"
                " ON CONFLICT (tenant_id, source_id) DO UPDATE"
                " SET deleted = true, deleted_at = GREATEST("
                "   COALESCE(source_state.deleted_at, EXCLUDED.deleted_at),"
                "   EXCLUDED.deleted_at),"
                " updated_at = now()",
                [str(tenant_id), str(source_id), deleted_at],
            )
            cursor.execute(
                "DELETE FROM source_pages WHERE tenant_id = %s AND source_id = %s",
                [str(tenant_id), str(source_id)],
            )
            if not self._partition_exists(cursor, tenant_id):
                return 0
            cursor.execute(
                "DELETE FROM chunks WHERE tenant_id = %s AND source_id = %s",
                [str(tenant_id), str(source_id)],
            )
            return cursor.rowcount

    # -------------------------------------------------------------------- pages
    def record_pages(
        self,
        tenant_id: uuid.UUID | str,
        source_id: uuid.UUID | str,
        version: int,
        updates: Sequence[PageUpdate],
    ) -> Progress | None:
        """Write what a pass learned about its pages and return the version's counters.

        A page only goes from open to ready or failed, never back: a page that is already
        ready stays ready when its rich pass finds nothing (it keeps its revision-1 chunks),
        and a failed page stays failed. `finished` is True for exactly one call per version:
        the one after which no page waits for the rich pass. Returns None when `version` is
        no longer current or the source was deleted (nothing written)."""
        rows = [
            (
                str(tenant_id), str(source_id), version, page.page_number,
                "ready" if page.searchable else "open" if page.rich_pending else "failed",
                page.rich_pending,
            )  # fmt: skip
            for page in updates
        ]
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            _lock_source(cursor, source_id)
            if _state(cursor, tenant_id, source_id) != (version, False):
                return None
            # Also for a scan-only PDF that has no chunks yet: the check for stuck versions
            # finds tenants by their partition (stuck_versions)
            self._ensure_partition(cursor, uuid.UUID(str(tenant_id)))
            if rows:
                cursor.executemany(
                    "INSERT INTO source_pages"
                    " (tenant_id, source_id, version, page_number, state, rich_pending)"
                    " VALUES (%s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (tenant_id, source_id, version, page_number) DO UPDATE SET"
                    " state = CASE WHEN source_pages.state = 'open' THEN EXCLUDED.state"
                    " ELSE source_pages.state END,"
                    " rich_pending = EXCLUDED.rich_pending, updated_at = now()",
                    rows,
                )
            progress = self._progress(cursor, tenant_id, source_id, version)
            if progress.pages_pending or progress.finished:
                return replace(progress, finished=False)
            cursor.execute(
                "UPDATE source_state SET finished_version = %s, updated_at = now()"
                " WHERE tenant_id = %s AND source_id = %s",
                [version, str(tenant_id), str(source_id)],
            )
            return replace(progress, finished=True)

    # ------------------------------------------------------- stuck versions (0015)
    def tenants_with_chunks(self) -> list[uuid.UUID]:
        """Tenants that have a partition, from the catalog (names only, no tenant data): the
        only cross-tenant list the worker has (RLS hides every row without a tenant)."""
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT c.relname FROM pg_inherits i"
                " JOIN pg_class c ON c.oid = i.inhrelid"
                " JOIN pg_class p ON p.oid = i.inhparent"
                " JOIN pg_namespace n ON n.oid = p.relnamespace"
                " WHERE p.relname = %s AND n.nspname = current_schema() ORDER BY c.relname",
                [PARENT],
            )
            names = [row[0] for row in cursor.fetchall()]
        return [uuid.UUID(name[len(PARENT) + 1 :]) for name in names if PARTITION.fullmatch(name)]

    def stuck_versions(
        self, tenant_id: uuid.UUID | str, *, quiet_minutes: int, finished_hours: int = 48
    ) -> list[tuple[uuid.UUID, int]]:
        """(source_id, version) of the tenant's current versions that may be stuck:
        - pages still wait for the rich pass, and none of the version's pages changed for
          `quiet_minutes` (a batch was lost, e.g. a worker died for good, or "ready" failed);
        - or the version finished in the last `finished_hours` (core may have missed "ready";
          the caller asks core)."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            cursor.execute(
                "SELECT s.source_id, s.version FROM source_state s"
                " JOIN source_pages p ON p.tenant_id = s.tenant_id"
                " AND p.source_id = s.source_id AND p.version = s.version"
                " WHERE NOT s.deleted"
                " GROUP BY s.source_id, s.version, s.finished_version, s.updated_at"
                " HAVING (bool_or(p.rich_pending)"
                "         AND max(p.updated_at) < now() - make_interval(mins => %s))"
                "     OR (s.finished_version = s.version"
                "         AND s.updated_at < now() - make_interval(mins => %s)"
                "         AND s.updated_at > now() - make_interval(hours => %s))"
                " ORDER BY s.source_id",
                [quiet_minutes, quiet_minutes, finished_hours],
            )
            return [(uuid.UUID(str(row[0])), row[1]) for row in cursor.fetchall()]

    def pending_pages(
        self, tenant_id: uuid.UUID | str, source_id: uuid.UUID | str, version: int
    ) -> list[int]:
        """Pages of the version that still wait for the rich pass, in order."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            cursor.execute(
                "SELECT page_number FROM source_pages WHERE tenant_id = %s AND source_id = %s"
                " AND version = %s AND rich_pending ORDER BY page_number",
                [str(tenant_id), str(source_id), version],
            )
            return [row[0] for row in cursor.fetchall()]

    def failed_pages(
        self, tenant_id: uuid.UUID | str, source_id: uuid.UUID | str, version: int
    ) -> list[int]:
        """Pages of the version without any usable text, in order."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            cursor.execute(
                "SELECT page_number FROM source_pages WHERE tenant_id = %s AND source_id = %s"
                " AND version = %s AND state = 'failed' ORDER BY page_number",
                [str(tenant_id), str(source_id), version],
            )
            return [row[0] for row in cursor.fetchall()]

    def progress(
        self, tenant_id: uuid.UUID | str, source_id: uuid.UUID | str, version: int
    ) -> Progress:
        """The version's counters; `finished` = its last page was already closed."""
        with tenant_transaction(tenant_id), connection.cursor() as cursor:
            return self._progress(cursor, tenant_id, source_id, version)

    def _progress(self, cursor, tenant_id, source_id, version: int) -> Progress:
        cursor.execute(
            "SELECT count(*), count(*) FILTER (WHERE state = 'ready'),"
            " count(*) FILTER (WHERE state = 'failed'), count(*) FILTER (WHERE rich_pending)"
            " FROM source_pages WHERE tenant_id = %s AND source_id = %s AND version = %s",
            [str(tenant_id), str(source_id), version],
        )
        total, ready, failed, pending = cursor.fetchone()
        cursor.execute(
            "SELECT finished_version FROM source_state WHERE tenant_id = %s AND source_id = %s",
            [str(tenant_id), str(source_id)],
        )
        row = cursor.fetchone()
        chunk_count = 0
        if self._partition_exists(cursor, tenant_id):
            cursor.execute(
                "SELECT count(*) FROM chunks WHERE tenant_id = %s AND source_id = %s"
                " AND version = %s",
                [str(tenant_id), str(source_id), version],
            )
            chunk_count = cursor.fetchone()[0]
        finished = row is not None and row[0] == version
        return Progress(total, ready, failed, pending, chunk_count, finished)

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
            cursor.execute(
                "DELETE FROM source_pages WHERE tenant_id = %s AND source_id = %s"
                " AND version IS DISTINCT FROM %s",
                [str(tenant_id), str(source_id), keep_version],
            )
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
            cursor.execute("DELETE FROM source_pages WHERE tenant_id = %s", [str(tenant_id)])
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
