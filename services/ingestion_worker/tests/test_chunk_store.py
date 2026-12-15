"""The chunks table and ChunkStore against the real Postgres (B16; decision 0004)."""

from __future__ import annotations

import uuid

import pytest
from django.conf import settings
from django.db import connection, transaction
from django.db.utils import DatabaseError

from ingestion.chunk_store import DIMENSIONS, ChunkStore, StoredChunk, partition_name
from platform_common.tenancy.db import find_tables_without_rls, tenant_transaction

pytestmark = pytest.mark.django_db(transaction=True)

MODEL = "gemini-embedding-001@768"


def vector(seed: int) -> list[float]:
    values = [0.0] * DIMENSIONS
    values[seed % DIMENSIONS] = 1.0
    return values


def chunks(*texts: str) -> list[StoredChunk]:
    return [
        StoredChunk(i, text, vector(i), section=("Help", f"Part {i}"))
        for i, text in enumerate(texts)
    ]


def rows(tenant_id, sql="SELECT source_id, version, page_number, revision, text FROM chunks"):
    with tenant_transaction(tenant_id), connection.cursor() as cursor:
        cursor.execute(sql + " ORDER BY version, page_number NULLS FIRST, chunk_index")
        return cursor.fetchall()


def one(sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone()


def write(store, tenant_id, source_id, version, page_number, stored, **options):
    """Start the version (as ingest_source does), then replace the page."""
    store.start_version(tenant_id, source_id, version)
    return store.replace_page(tenant_id, source_id, version, page_number, stored, **options)


@pytest.fixture
def store():
    return ChunkStore()


@pytest.fixture
def tenant():
    tenant_id = uuid.uuid4()
    yield tenant_id
    ChunkStore().drop_tenant(tenant_id)


@pytest.fixture
def other_tenant():
    tenant_id = uuid.uuid4()
    yield tenant_id
    ChunkStore().drop_tenant(tenant_id)


# ---------------------------------------------------------------------- the table
def test_chunks_is_partitioned_by_tenant_without_a_default_partition():
    assert (
        one("SELECT partstrat FROM pg_partitioned_table WHERE partrelid = 'chunks'::regclass")[0]
        == "l"
    )
    assert (
        one(
            "SELECT count(*) FROM pg_partitioned_table WHERE partrelid = 'chunks'::regclass"
            " AND partdefid <> 0"
        )[0]
        == 0
    )


def test_columns_for_b20():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = 'chunks'"
        )
        columns = dict(cursor.fetchall())
    for name in (
        "tenant_id", "source_id", "version", "page_number", "revision", "url", "text",
        "embedding", "embedding_model", "section", "chunk_index", "text_search",
    ):  # fmt: skip
        assert name in columns, name
    embedding_type = one(
        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute"
        " WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
    )[0]
    assert embedding_type == "vector(768)"


def test_writing_for_a_tenant_without_partition_fails_loudly(tenant):
    with pytest.raises(DatabaseError, match="no partition"):
        with tenant_transaction(tenant), connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO chunks (tenant_id, source_id, version, chunk_index, text,"
                " embedding, embedding_model) VALUES (%s, %s, 1, 0, 'x', %s::vector, %s)",
                [str(tenant), str(uuid.uuid4()), str(vector(0)), MODEL],
            )


# ------------------------------------------------------------------ partitions, RLS
def test_first_chunks_create_the_partition_with_rls_and_indexes(store, tenant):
    write(store, tenant, uuid.uuid4(), 1, 1, chunks("Refunds within 14 days."),
                       embedding_model=MODEL)  # fmt: skip

    name = partition_name(tenant)
    assert one("SELECT relispartition FROM pg_class WHERE relname = %s", [name])[0] is True
    assert find_tables_without_rls() == []  # parent and the new partition (0004, point 7)
    with connection.cursor() as cursor:
        cursor.execute("SELECT indexdef FROM pg_indexes WHERE tablename = %s", [name])
        indexes = " ".join(row[0] for row in cursor.fetchall())
    assert "USING hnsw" in indexes and "vector_cosine_ops" in indexes
    assert "USING gin (text_search)" in indexes


def test_one_tenant_never_sees_another_tenants_chunks(store, tenant, other_tenant):
    source = uuid.uuid4()
    write(store, tenant, source, 1, 1, chunks("Tenant A text."), embedding_model=MODEL)
    write(store, other_tenant, uuid.uuid4(), 1, 1, chunks("Tenant B text."),
                       embedding_model=MODEL)  # fmt: skip

    assert [r[4] for r in rows(tenant)] == ["Tenant A text."]
    assert [r[4] for r in rows(other_tenant)] == ["Tenant B text."]
    # Even naming the other tenant explicitly returns nothing
    with tenant_transaction(other_tenant), connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM chunks WHERE tenant_id = %s", [str(tenant)])
        assert cursor.fetchone()[0] == 0
    assert store.count(other_tenant, source, 1) == 0


def test_without_a_tenant_nothing_is_visible(store, tenant):
    write(store, tenant, uuid.uuid4(), 1, 1, chunks("Hidden."), embedding_model=MODEL)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM chunks")
        assert cursor.fetchone()[0] == 0


def test_a_tenant_cannot_write_rows_for_another_tenant(store, tenant, other_tenant):
    write(store, other_tenant, uuid.uuid4(), 1, 1, chunks("B."), embedding_model=MODEL)
    with pytest.raises(DatabaseError, match="row-level security"):
        with tenant_transaction(tenant), connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO chunks (tenant_id, source_id, version, chunk_index, text,"
                " embedding, embedding_model) VALUES (%s, %s, 1, 0, 'x', %s::vector, %s)",
                [str(other_tenant), str(uuid.uuid4()), str(vector(0)), MODEL],
            )


# --------------------------------------------------------------- pages and versions
def test_replacing_a_page_swaps_its_chunks_only(store, tenant):
    source = uuid.uuid4()
    write(store, tenant, source, 1, 1, chunks("p1 old a", "p1 old b"), embedding_model=MODEL)
    write(store, tenant, source, 1, 2, chunks("p2 stays"), embedding_model=MODEL)

    written = write(
        store, tenant, source, 1, 1, chunks("p1 new"), embedding_model=MODEL, revision=2
    )

    assert written == 1
    assert [(r[2], r[3], r[4]) for r in rows(tenant)] == [(1, 2, "p1 new"), (2, 1, "p2 stays")]
    assert store.count(tenant, source, 1) == 2


def test_documents_without_pages_use_page_none(store, tenant):
    source = uuid.uuid4()
    write(store, tenant, source, 1, None, chunks("docx a", "docx b"), embedding_model=MODEL)
    write(store, tenant, source, 1, None, chunks("docx new"), embedding_model=MODEL)
    assert [r[4] for r in rows(tenant)] == ["docx new"]


def test_url_section_and_empty_chunks(store, tenant):
    source = uuid.uuid4()
    written = write(
        store,
        tenant, source, 1, 3, [*chunks("Real text."), StoredChunk(1, "   ", vector(1))],
        embedding_model=MODEL, url="https://example.com/help",
    )  # fmt: skip
    assert written == 1
    url, section, model = rows(tenant, "SELECT url, section, embedding_model FROM chunks")[0]
    assert (url, section, model) == ("https://example.com/help", ["Help", "Part 0"], MODEL)


def test_delete_source_all_versions_or_all_but_one(store, tenant):
    source, other = uuid.uuid4(), uuid.uuid4()
    for version in (1, 2, 3):
        write(store, tenant, source, version, 1, chunks(f"v{version}"), embedding_model=MODEL)
    write(store, tenant, other, 1, 1, chunks("other source"), embedding_model=MODEL)

    assert store.delete_source(tenant, source, keep_version=3) == 2
    assert [r[4] for r in rows(tenant)] == ["other source", "v3"]
    assert store.delete_source(tenant, source) == 1
    assert [r[4] for r in rows(tenant)] == ["other source"]
    assert store.delete_source(uuid.uuid4(), source) == 0  # tenant without partition


def test_drop_tenant_removes_the_partition(store):
    tenant = uuid.uuid4()
    write(store, tenant, uuid.uuid4(), 1, 1, chunks("bye"), embedding_model=MODEL)
    assert store.drop_tenant(tenant) is True
    assert one("SELECT count(*) FROM pg_class WHERE relname = %s", [partition_name(tenant)])[0] == 0
    assert store.drop_tenant(tenant) is False  # safe to run again


def test_wrong_vector_size_is_refused(store, tenant):
    with pytest.raises(ValueError, match="768"):
        write(store, tenant, uuid.uuid4(), 1, 1, [StoredChunk(0, "x", [1.0, 2.0])],
                           embedding_model=MODEL)  # fmt: skip


# ----------------------------------------------------------- search for B20 (sketch)
@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("Gold plan costs 290 INR per month.", "290"),
        ("सामान वापस मिलने के बाद चौदह दिनों के भीतर पैसा लौटाया जाता है।", "चौदह"),
        ("Los reembolsos se pagan en catorce días.", "catorce"),
        ("Les remboursements sont versés dans les quatorze jours.", "quatorze"),
        ("Erstattungen werden innerhalb von vierzehn Tagen gezahlt.", "vierzehn"),
        ("Model DeskJet 2800e needs cartridge 305.", "2800e"),
    ],
)
def test_keyword_search_works_in_every_language(store, tenant, text, word):
    write(store, tenant, uuid.uuid4(), 1, 1, chunks(text, "Unrelated text about shipping."),
                       embedding_model=MODEL)  # fmt: skip
    found = rows(
        tenant,
        "SELECT source_id, version, page_number, revision, text FROM chunks"
        f" WHERE text_search @@ plainto_tsquery('simple', '{word}')",
    )
    assert [r[4] for r in found] == [text]


def test_vector_search_finds_the_nearest_chunk(store, tenant):
    write(store, tenant, uuid.uuid4(), 1, 1, chunks("zero", "one", "two"),
                       embedding_model=MODEL)  # fmt: skip
    with tenant_transaction(tenant), connection.cursor() as cursor:
        cursor.execute(
            "SELECT text FROM chunks ORDER BY embedding <=> %s::vector LIMIT 1", [str(vector(2))]
        )
        assert cursor.fetchone()[0] == "two"


# ------------------------------------------------------------- chat-service's role
def test_chat_role_can_only_read_the_chunks_table(store, tenant):
    role = settings.CHAT_DB_USER
    if one("SELECT count(*) FROM pg_roles WHERE rolname = %s", [role])[0] == 0:
        pytest.skip(f"role {role} does not exist (CHAT_DB_PASSWORD empty in .env)")
    write(store, tenant, uuid.uuid4(), 1, 1, chunks("x"), embedding_model=MODEL)

    def can(privilege, table="chunks"):
        return one("SELECT has_table_privilege(%s, %s, %s)", [role, table, privilege])[0]

    assert can("SELECT") is True
    for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
        assert can(privilege) is False, privilege
    assert can("SELECT", partition_name(tenant)) is False  # only through the parent (RLS)
    super_, bypass = one("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", [role])
    assert (super_, bypass) == (False, False)


def test_the_chat_role_also_gets_cores_active_version_view_if_it_exists():
    """Core's migration (PR-B) or ours can run first: whichever runs second grants (0004)."""
    from ingestion.chunk_store import grant_chat_reader

    role = settings.CHAT_DB_USER
    if one("SELECT count(*) FROM pg_roles WHERE rolname = %s", [role])[0] == 0:
        pytest.skip(f"role {role} does not exist (CHAT_DB_PASSWORD empty in .env)")
    with connection.cursor() as cursor:
        cursor.execute("CREATE SCHEMA IF NOT EXISTS core")
        cursor.execute("DROP VIEW IF EXISTS core.knowledge_active_versions")
    assert grant_chat_reader() == ["ingestion.chunks"]  # no view yet: only the chunks
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE VIEW core.knowledge_active_versions AS"
                " SELECT NULL::uuid AS tenant_id, NULL::uuid AS source_id, 1 AS active_version"
            )
        assert grant_chat_reader() == ["ingestion.chunks", "core.knowledge_active_versions"]
        privileges = one(
            "SELECT has_table_privilege(%s, 'core.knowledge_active_versions', 'SELECT'),"
            " has_table_privilege(%s, 'core.knowledge_active_versions', 'INSERT')",
            [role, role],
        )
        assert privileges == (True, False)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP VIEW IF EXISTS core.knowledge_active_versions")


# ------------------------------------------------- source state (contract, one lock)
def test_an_older_version_never_writes(store, tenant):
    source = uuid.uuid4()
    assert store.start_version(tenant, source, 2) is True
    assert store.start_version(tenant, source, 1) is False  # v1's job arrives late
    assert store.replace_page(tenant, source, 1, 1, chunks("old"), embedding_model=MODEL) is None
    assert store.replace_page(tenant, source, 2, 1, chunks("new"), embedding_model=MODEL) == 1
    assert store.start_version(tenant, source, 3) is True
    # v2's job still running when v3 started: it stops without writing
    assert store.replace_page(tenant, source, 2, 2, chunks("late"), embedding_model=MODEL) is None
    assert [r[4] for r in rows(tenant)] == ["new"]


def test_nothing_is_written_after_a_delete(store, tenant):
    source = uuid.uuid4()
    write(store, tenant, source, 1, 1, chunks("a", "b"), embedding_model=MODEL)

    assert store.mark_deleted(tenant, source) == 2
    assert rows(tenant) == []
    assert store.replace_page(tenant, source, 1, 2, chunks("late"), embedding_model=MODEL) is None
    assert store.start_version(tenant, source, 2) is False  # also no new version
    assert rows(tenant) == []
    assert store.mark_deleted(tenant, source) == 0  # safe to run again


def test_a_page_is_never_written_without_start_version(store, tenant):
    assert (
        store.replace_page(tenant, uuid.uuid4(), 1, 1, chunks("x"), embedding_model=MODEL) is None
    )


def test_source_state_has_rls_and_is_not_for_the_chat_role(store, tenant, other_tenant):
    source = uuid.uuid4()
    store.start_version(tenant, source, 1)
    with tenant_transaction(other_tenant), connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM source_state")
        assert cursor.fetchone()[0] == 0
    assert find_tables_without_rls() == []
    role = settings.CHAT_DB_USER
    if one("SELECT count(*) FROM pg_roles WHERE rolname = %s", [role])[0]:
        assert one("SELECT has_table_privilege(%s, 'source_state', 'SELECT')", [role])[0] is False


def test_drop_tenant_also_forgets_its_sources(store):
    tenant, source = uuid.uuid4(), uuid.uuid4()
    write(store, tenant, source, 1, 1, chunks("x"), embedding_model=MODEL)
    store.mark_deleted(tenant, uuid.uuid4())
    store.drop_tenant(tenant)
    with tenant_transaction(tenant), connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM source_state")
        assert cursor.fetchone()[0] == 0
