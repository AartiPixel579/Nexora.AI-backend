"""Retrieval (B20): the right chunks come back, never another tenant's (decision 0020).

Vectors are chosen by the tests (FakeEmbedder): "meaning" is a direction, so the ranking,
merging, filters and the "nothing relevant" rule are checked exactly, without Google.
tests/test_retrieval_quality.py checks the same with real Gemini embeddings.
"""

import logging
import uuid

import pytest
from django.conf import settings
from django.db import DatabaseError, connections

from platform_common.tenancy.db import tenant_transaction
from retrieval.search import search
from tests.conftest import FakeEmbedder, activate, add_chunk, topic, vector

# Committed data, read over the "knowledge" connection as nexora_chat_reader (conftest)
pytestmark = [
    pytest.mark.django_db(transaction=True, databases=["default", "knowledge"]),
    pytest.mark.usefixtures("knowledge"),
]

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()


def source(tenant_id, *texts_and_vectors, version: int = 1, **fields):
    """One active source with the given (text, vector) chunks. Returns (source_id, ids)."""
    source_id = uuid.uuid4()
    ids = [
        add_chunk(tenant_id, text, vec, source_id=source_id, version=version, chunk_index=i,
                  **fields)
        for i, (text, vec) in enumerate(texts_and_vectors)
    ]  # fmt: skip
    activate(tenant_id, source_id, version)
    return source_id, ids


def ask(tenant_id, question, question_vector, **kwargs):
    return search(tenant_id, question, embedder=FakeEmbedder({question: question_vector}), **kwargs)


# ---------------------------------------------------------------------
# The right chunks come back
# ---------------------------------------------------------------------
def test_the_closest_chunk_by_meaning_comes_first():
    _, (returns, shipping) = source(
        TENANT_A,
        ("Products can be returned within 30 days of delivery.", topic(0)),
        ("Express delivery takes 2 days in metro cities.", topic(1)),
    )

    result = ask(TENANT_A, "How long can I send things back?", vector((0, 1), (1, 0.3)))

    assert result.relevant is True
    assert [c.id for c in result.chunks][:2] == [returns, shipping]
    assert result.chunks[0].similarity == pytest.approx(result.best_similarity)
    assert result.best_similarity > settings.RETRIEVAL_MIN_SIMILARITY


def test_a_product_code_is_found_by_keywords_even_when_the_meaning_is_far():
    # Embeddings are weak on codes and numbers (decision 0017): keywords catch them
    _, (earbuds, _) = source(
        TENANT_A,
        ("Model AB-1234 wireless earbuds: battery lasts 30 hours.", topic(5)),
        ("Our support team answers emails within a day.", topic(6)),
    )

    result = ask(TENANT_A, "Battery of AB-1234?", topic(7))  # similarity 0 to both

    assert result.relevant is True
    assert result.chunks[0].id == earbuds
    assert result.chunks[0].keyword_score > 0


def test_a_keyword_match_ranks_above_an_equally_close_chunk_without_one():
    _, (fee_text, other) = source(
        TENANT_A,
        ("Orders below 999 rupees have a shipping fee.", topic(2)),
        ("Parcels travel with our partners.", topic(2)),
    )

    result = ask(TENANT_A, "Shipping fee below 999?", topic(2))

    assert [c.id for c in result.chunks] == [fee_text, other]
    assert result.chunks[0].score > result.chunks[1].score


def test_the_chunk_carries_what_the_answer_needs_to_cite_it():
    source_id, (chunk_id,) = source(
        TENANT_A,
        ("Electronics come with a 1-year warranty.", topic(3)),
        page_number=4,
        url="https://shop.example/help/warranty",
        section=["Help", "Warranty"],
    )

    (chunk,) = ask(TENANT_A, "Warranty?", topic(3)).chunks

    assert (chunk.id, chunk.source_id, chunk.version) == (chunk_id, source_id, 1)
    assert (chunk.page_number, chunk.url) == (4, "https://shop.example/help/warranty")
    assert chunk.section == ["Help", "Warranty"]
    assert chunk.text == "Electronics come with a 1-year warranty."


def test_at_most_the_requested_number_of_chunks():
    source(TENANT_A, *[(f"Fact number {i}.", vector((0, 1), (i + 1, 0.1))) for i in range(10)])

    result = ask(TENANT_A, "Facts?", topic(0), limit=3)

    assert len(result.chunks) == 3


# ---------------------------------------------------------------------
# Nothing relevant: say so instead of guessing
# ---------------------------------------------------------------------
def test_an_off_topic_question_finds_nothing_even_with_common_words():
    source(TENANT_A, ("The store is open from 9 to 7.", topic(0)))

    # Shares "the" with the chunk, but no meaning and no number or code
    result = ask(TENANT_A, "Who won the cricket world cup?", topic(9))

    assert result.relevant is False
    assert result.chunks == []
    assert result.best_similarity == pytest.approx(0, abs=1e-6)


def test_a_tenant_without_knowledge_finds_nothing():
    result = ask(uuid.uuid4(), "Anything?", topic(0))

    assert result.relevant is False
    assert result.best_similarity is None


def test_an_empty_question_asks_nothing():
    embedder = FakeEmbedder(default=topic(0))

    result = search(TENANT_A, "   ", embedder=embedder)

    assert result.relevant is False
    assert embedder.asked == []


# ---------------------------------------------------------------------
# Only what the chatbot may answer from
# ---------------------------------------------------------------------
def test_another_tenants_chunks_never_appear():
    source(TENANT_B, ("Secret price list of company B: AB-1234 costs 10 rupees.", topic(4)))
    _, (mine,) = source(TENANT_A, ("Company A ships everywhere.", topic(1)))

    # The question matches B's chunk exactly, by meaning AND by keywords
    result = ask(TENANT_A, "Price of AB-1234?", topic(4))

    assert [c.id for c in result.chunks] in ([], [mine])
    assert all("company B" not in c.text for c in result.chunks)
    assert ask(TENANT_B, "Price of AB-1234?", topic(4)).relevant is True  # B does find it


def test_only_the_active_version_is_searched():
    source_id = uuid.uuid4()
    add_chunk(TENANT_A, "Returns within 14 days (old policy).", topic(0), source_id=source_id,
              version=1)  # fmt: skip
    new = add_chunk(TENANT_A, "Returns within 30 days.", topic(0), source_id=source_id, version=2)
    activate(TENANT_A, source_id, version=2)

    result = ask(TENANT_A, "Returns?", topic(0))

    assert [c.id for c in result.chunks] == [new]


def test_a_source_without_an_active_version_is_not_searched():
    # Not in core's view: still being read for the first time, or being deleted
    add_chunk(TENANT_A, "Being deleted: returns within 30 days.", topic(0))

    assert ask(TENANT_A, "Returns?", topic(0)).relevant is False


def test_chunks_of_another_embedding_model_are_ignored():
    source(TENANT_A, ("Returns within 30 days.", topic(0)), model="other-model@1536")

    assert ask(TENANT_A, "Returns?", topic(0)).relevant is False


# ---------------------------------------------------------------------
# Privacy and setup
# ---------------------------------------------------------------------
def test_the_question_text_is_never_logged(caplog):
    source(TENANT_A, ("Returns within 30 days.", topic(0)))
    question = "Can <PERSON_1> return the blue kettle?"

    with caplog.at_level(logging.DEBUG, logger="retrieval"):
        ask(TENANT_A, question, topic(0))

    assert caplog.records  # it does log (counts and scores)
    assert "kettle" not in caplog.text


def test_retrieval_reads_as_the_read_only_chat_role():
    knowledge = settings.DATABASES["knowledge"]
    with connections["knowledge"].cursor() as cursor:
        cursor.execute("SELECT current_user")
        (user,) = cursor.fetchone()

    assert user == knowledge["USER"] == "nexora_chat_reader"
    assert user != settings.DATABASES["default"]["USER"]
    assert knowledge["ATOMIC_REQUESTS"] is False


def test_the_read_only_role_cannot_change_chunks():
    with (
        pytest.raises(DatabaseError, match="permission denied"),
        tenant_transaction(TENANT_A, using="knowledge"),
        connections["knowledge"].cursor() as cursor,
    ):
        cursor.execute("DELETE FROM ingestion.chunks")
