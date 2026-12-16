"""Hybrid search over a tenant's chunks (B20; decision 0020).

    result = search(tenant_id, masked_question)

1. The question becomes a vector (embedder.py: gemini-embedding-001, 768, RETRIEVAL_QUERY).
2. One SQL query, as chat-service's read-only role (database alias "knowledge"):
   - meaning: the closest chunks by cosine similarity (pgvector, HNSW index);
   - keywords: chunks sharing words with the question (Postgres full-text search on the
     `simple` configuration, the same as the chunks' `text_search` column; prices, numbers
     and product codes, which embeddings find badly - decision 0017's benchmark);
   - both lists merged with reciprocal rank fusion: score = 1/(60 + rank in each list).
   Only chunks of the version the chatbot answers from (core's view
   knowledge_active_versions: never an old version, never a source being deleted), only
   with the same embedding label, and only this tenant's: Row-Level Security AND an
   explicit tenant_id filter.
3. Relevant enough? Yes if the closest chunk's similarity reaches RETRIEVAL_MIN_SIMILARITY,
   or a chunk contains a "code" word of the question (a word with a digit: 999, AB-1234).
   Otherwise no chunks at all: the chatbot says it does not know instead of guessing.

The question must already have gone through the privacy layers (the chat flow masks every
message once, before it is saved or sent to an AI model). Question texts are never logged.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from django.conf import settings
from django.db import connections

from platform_common.tenancy.db import tenant_transaction
from retrieval.embedder import LABEL, GeminiEmbedder

logger = logging.getLogger(__name__)

DATABASE = "knowledge"  # chat-service's read-only role (settings.DATABASES)
RRF_K = 60  # the usual constant for reciprocal rank fusion
MAX_QUESTION_CHARS = 2000


@dataclass(frozen=True)
class FoundChunk:
    id: uuid.UUID
    source_id: uuid.UUID
    version: int
    page_number: int | None
    url: str | None
    section: list[str]
    text: str
    similarity: float | None  # cosine similarity, None = found by keywords only
    keyword_score: float | None  # None = found by meaning only
    score: float  # the merged rank score: higher is better


@dataclass(frozen=True)
class RetrievalResult:
    relevant: bool
    chunks: list[FoundChunk] = field(default_factory=list)
    best_similarity: float | None = None


SEARCH_SQL = """
WITH words AS (
    SELECT DISTINCT word
    FROM unnest(tsvector_to_array(to_tsvector('simple', %(question)s))) AS word
    WHERE length(word) >= 2
),
query AS (
    SELECT
        (SELECT to_tsquery('simple', string_agg(quote_literal(word), ' | ')) FROM words)
            AS any_word,
        (SELECT to_tsquery('simple', string_agg(quote_literal(word), ' | '))
         FROM words WHERE word ~ '[0-9]') AS code
),
active AS (
    SELECT source_id, active_version
    FROM core.knowledge_active_versions
    WHERE tenant_id = %(tenant)s
),
by_meaning AS (
    SELECT c.id, 1 - (c.embedding <=> %(vector)s::vector) AS similarity
    FROM ingestion.chunks c
    JOIN active a ON a.source_id = c.source_id AND a.active_version = c.version
    WHERE c.tenant_id = %(tenant)s AND c.embedding_model = %(model)s
    ORDER BY c.embedding <=> %(vector)s::vector
    LIMIT %(candidates)s
),
by_keywords AS (
    SELECT c.id,
           ts_rank_cd(c.text_search, q.any_word) AS keyword_score,
           (q.code IS NOT NULL AND c.text_search @@ q.code) AS code_match
    FROM ingestion.chunks c
    JOIN active a ON a.source_id = c.source_id AND a.active_version = c.version
    CROSS JOIN query q
    WHERE c.tenant_id = %(tenant)s AND c.embedding_model = %(model)s
      AND q.any_word IS NOT NULL AND c.text_search @@ q.any_word
    ORDER BY keyword_score DESC, c.id
    LIMIT %(candidates)s
),
merged AS (
    SELECT COALESCE(m.id, k.id) AS id,
           m.similarity,
           k.keyword_score,
           COALESCE(k.code_match, false) AS code_match,
           COALESCE(1.0 / (%(rrf_k)s + m.rank), 0)
               + COALESCE(1.0 / (%(rrf_k)s + k.rank), 0) AS score,
           max(m.similarity) OVER () AS best_similarity,
           bool_or(COALESCE(k.code_match, false)) OVER () AS any_code_match
    FROM (SELECT id, similarity, row_number() OVER (ORDER BY similarity DESC, id) AS rank
          FROM by_meaning) m
    FULL OUTER JOIN
         (SELECT id, keyword_score, code_match,
                 row_number() OVER (ORDER BY keyword_score DESC, id) AS rank
          FROM by_keywords) k
      ON k.id = m.id
)
SELECT c.id, c.source_id, c.version, c.page_number, c.url, c.section, c.text,
       m.similarity, m.keyword_score, m.score, m.best_similarity, m.any_code_match
FROM merged m
JOIN ingestion.chunks c ON c.tenant_id = %(tenant)s AND c.id = m.id
ORDER BY m.score DESC, c.id
LIMIT %(limit)s
"""


def search(
    tenant_id: uuid.UUID | str,
    question: str,
    *,
    embedder=None,
    limit: int | None = None,
) -> RetrievalResult:
    """The tenant's chunks that answer the (already masked) question, best first."""
    question = (question or "").strip()[:MAX_QUESTION_CHARS]
    if not question:
        return RetrievalResult(relevant=False)

    embedder = embedder or GeminiEmbedder()
    vector = embedder.embed_question(question)
    params = {
        "question": question,
        "tenant": str(tenant_id),
        "vector": to_pgvector(vector),
        "model": LABEL,
        "candidates": settings.RETRIEVAL_CANDIDATES,
        "rrf_k": RRF_K,
        "limit": limit or settings.RETRIEVAL_TOP_K,
    }
    with tenant_transaction(tenant_id, using=DATABASE), connections[DATABASE].cursor() as cur:
        # Filtered HNSW search (pgvector 0.8+): keep scanning until enough rows pass the
        # version filter instead of returning too few. The first line loads pgvector, so
        # its settings exist; older pgvector versions (no such setting) skip this.
        cur.execute("SELECT '[0]'::vector")
        cur.execute(
            "SELECT set_config(name, 'relaxed_order', true) FROM pg_settings"
            " WHERE name = 'hnsw.iterative_scan'"
        )
        cur.execute(SEARCH_SQL, params)
        rows = cur.fetchall()

    best_similarity = rows[0][10] if rows else None
    any_code_match = bool(rows and rows[0][11])
    relevant = any_code_match or (
        best_similarity is not None and best_similarity >= settings.RETRIEVAL_MIN_SIMILARITY
    )
    logger.info(
        "Retrieval: %s candidate(s), best similarity %s, code match %s, relevant %s",
        len(rows),
        None if best_similarity is None else round(best_similarity, 3),
        any_code_match,
        relevant,
    )
    if not relevant:
        return RetrievalResult(relevant=False, best_similarity=best_similarity)
    chunks = [
        FoundChunk(
            id=row[0],
            source_id=row[1],
            version=row[2],
            page_number=row[3],
            url=row[4],
            section=list(row[5] or []),
            text=row[6],
            similarity=row[7],
            keyword_score=row[8],
            score=float(row[9]),
        )
        for row in rows
    ]
    return RetrievalResult(relevant=True, chunks=chunks, best_similarity=best_similarity)


def to_pgvector(vector: list[float]) -> str:
    """pgvector's text format: [0.1,0.2,...]."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"
