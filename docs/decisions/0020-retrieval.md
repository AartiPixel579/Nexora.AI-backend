# 0020 – Retrieval: finding the chunks that answer a question (B20)

- **Date:** 2026-12-16
- **Status:** Accepted (Aarti), to be reviewed by Kiran in the B20 PR
- **Task:** B20
- **Builds on:** 0004 (chunk storage, points 10-13), 0015 (fast-first, active versions),
  0017 (embedding model), 0018 (privacy and data location)

## Decision

1. **Where:** a Python function in chat-service, `retrieval.search.search(tenant_id,
   question)`, called by the chat flow (B21). No HTTP endpoint, so no contract change.
2. **Who reads:** the read-only role `nexora_chat_reader` (database alias `knowledge`), which
   may only `SELECT` `ingestion.chunks` and `core.knowledge_active_versions` (0004). Every
   search runs in `tenant_transaction(tenant, using="knowledge")`, so Row-Level Security
   applies, and the SQL also filters `tenant_id` explicitly (two independent guards).
3. **The question is already masked.** The chat flow masks every message once with the
   privacy layers (before it is saved or sent to any AI model, 0018 amendment); `search()`
   gets that masked text. Question texts are never logged (only counts and scores).
4. **Question vector:** `gemini-embedding-001`, 768 dimensions, task type `RETRIEVAL_QUERY`,
   normalised: exactly how the worker embeds chunks (`RETRIEVAL_DOCUMENT`). Only chunks with
   the same label `gemini-embedding-001@768` are compared. Chat-service has its own small
   embedder (`retrieval/embedder.py`, same SDK and version as the worker) because it cannot
   import the worker's code. One short retry, then `EmbeddingUnavailable`: a user is waiting.
5. **Hybrid search, one SQL query:**
   - meaning: the 30 closest chunks by cosine similarity (pgvector HNSW; pgvector 0.8's
     iterative scan so the version filter cannot leave too few rows);
   - keywords: the 30 best chunks sharing words with the question (full-text search, `simple`
     configuration like the chunks' `text_search` column, words OR-ed). This finds prices,
     numbers and product codes, which embeddings find badly (0017's benchmark);
   - merged by **reciprocal rank fusion** (score = 1/(60 + rank) per list, summed): no
     tuning, and a chunk found by both rises to the top. The best 6 are returned
     (`RETRIEVAL_TOP_K`).
   - Only the version the chatbot answers from: joined to `core.knowledge_active_versions`
     (never an old version, never a source being deleted; a first upload's ready pages
     already count while `partially_ready`).
6. **"Nothing relevant enough":** relevant only if the closest chunk's cosine similarity
   reaches `RETRIEVAL_MIN_SIMILARITY` (default 0.6) **or** a chunk contains a "code" word of
   the question (a word with a digit, e.g. `999`, `AB-1234`). Otherwise `search()` returns no
   chunks at all and the chatbot says it does not know, instead of guessing. Common words
   alone ("the", "is") never make a chunk relevant.

## Evidence

- `tests/test_retrieval.py` (CI, no Google): ranking by meaning, a product code found by
  keywords, keyword tie-break, citation fields, limits, off-topic questions find nothing,
  another tenant's chunks never appear (even for an exact match), only active versions,
  other embedding labels ignored, question text not logged, and the search really runs as
  `nexora_chat_reader` (which cannot change chunks).
- `tests/test_retrieval_quality.py` (manual, real Gemini, `pytest -m quality -s`): a made-up
  help centre (`retrieval/testset/help_centre.json`) with questions in English, Hindi,
  Spanish, French and German (plus Hinglish and cross-language questions) and off-topic
  questions. Passes when the right chunk is in the top 3 for at least 90% of questions and
  no off-topic question reaches the threshold. Its output is used to tune the threshold.
- **Result (2026-12-16, Aarti's laptop, Gemini API free tier, made-up data):**
  - right chunk in the top 3 for **31 of 32** questions (rank 1 for 20); every language
    passed, including Hinglish ("refund kab milega?", rank 1) and the product code in
    English and Hindi (found by keywords, rank 1);
  - the one miss: "Can I pay cash when the parcel arrives?" (English question, Hindi chunk)
    came 5th, so it is still among the 6 chunks given to the answer model;
  - similarity of the right chunk: at least **0.667**; best similarity of off-topic
    questions: at most **0.555**. The threshold **0.6** sits in that gap, so all 5
    off-topic questions found nothing.

## Open points

1. **Threshold:** 0.6 fits the test set (gap 0.555-0.667); re-check with a pilot client's
   real documents, where off-topic questions may come closer.
2. **Rank 1 vs top 3:** 12 of 32 right chunks came 2nd or 3rd. Common words ("to", "a",
   "है") match many chunks in the keyword list and can push the closest chunk down.
   Options if real data shows this matters: give keywords less weight, or use only longer
   or rarer words and numbers for the keyword list. Measure first, with the same test.
3. **Region:** question embeddings go to Google like chunk embeddings (0017/0018); the
   Vertex region choice for India (Mumbai) is open (0018 amendment).
4. **Later, if needed:** a reranking step, per-language full-text configurations (stemming),
   and conversation context (follow-up questions) once B21 exists.
