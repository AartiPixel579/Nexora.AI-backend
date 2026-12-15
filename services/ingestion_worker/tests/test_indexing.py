"""Pages → chunks → embeddings → stored chunks (B16), with the fake embedder."""

import uuid

import pytest

from ingestion.chunk_store import ChunkStore
from ingestion.indexing import Indexer, default_embedder, pages_from_markdown
from tests.test_pipeline import ARTICLE, FakeEmbedder


def test_pdf_text_is_cut_at_its_page_markers():
    markdown = "<!-- page 1 -->\n\n# One\n\nText one.\n\n<!-- page 2 -->\n\n<!-- page 3 -->\nThree."
    pages = pages_from_markdown(markdown)
    assert [(p.page_number, p.markdown) for p in pages] == [
        (1, "# One\n\nText one."), (2, ""), (3, "Three."),
    ]  # fmt: skip


def test_docx_text_has_no_pages():
    assert [(p.page_number, p.markdown) for p in pages_from_markdown("# Form\n\nText.\n")] == [
        (None, "# Form\n\nText.")
    ]


@pytest.mark.django_db(transaction=True)
def test_docx_counts_chunks_but_no_pages():
    tenant, source = uuid.uuid4(), uuid.uuid4()
    store = ChunkStore()
    store.start_version(tenant, source, 1)
    try:
        result = Indexer(store, FakeEmbedder()).index(
            tenant, source, 1, pages_from_markdown(f"# Form\n\n{ARTICLE}"), title="Form"
        )
        assert result.chunk_count == 1
        assert (result.pages_total, result.pages_ready, result.pages_failed) == (None, None, None)
        assert store.count(tenant, source, 1) == 1
    finally:
        store.drop_tenant(tenant)


@pytest.mark.parametrize(("vertex", "batch"), [("", 20), ("true", 1)])
def test_vertex_embeds_one_text_per_call(monkeypatch, vertex, batch):
    monkeypatch.setenv("GEMINI_USE_VERTEX", vertex)
    embedder = default_embedder()
    assert (embedder.model, embedder.dimensions, embedder.batch_size) == (
        "gemini-embedding-001", 768, batch,
    )  # fmt: skip
