# 0017 - Embedding model and vector size (B16)

- **Status:** Accepted after the benchmark below (Kiran), to be reviewed by Aarti: vector size
  **768** (was proposed 1,536)
- **Date:** 2026-12-14, benchmark result 2026-12-15
- **Applies to:** B16 (chunks + index, ingestion worker), B20 (retrieval: questions are embedded
  with the same model and size, Aarti)
- **Builds on:** 0004 (chunk storage, pgvector + HNSW per tenant partition), 0015 (open question
  "Embedding model"), 0018 (Gemini reads the documents)

## Context
Every chunk gets a vector; B20 embeds the question with the same model and compares. The
choice fixes the column type of `chunks` and is expensive to change later: a new model means
re-embedding every chunk of every client. Requirements (0015): multilingual (Hindi now, all
major languages later), fast enough for the 1-minute target, small memory in the worker,
client text protected (data agreement, region).

Limits that matter (pgvector 0.8.0, 0001): an HNSW index takes a `vector` column of at most
**2,000 dimensions**, or a `halfvec` (16-bit) column of at most 4,000.

## Options
| | Gemini `gemini-embedding-001` (Vertex AI) | OpenAI `text-embedding-3-small` / `-large` | BGE-M3 (self-hosted, open model) |
|---|---|---|---|
| Languages | 100+ (top of the MTEB multilingual board when released) | many; `-large` is the stronger one for non-English | 100+ |
| Vector size | 3,072 by default; 1,536 or 768 recommended for smaller (Matryoshka) | 1,536 / 3,072, can be shortened | 1,024 |
| Input per chunk | up to 2,048 tokens | ~8,191 tokens | 8,192 tokens |
| Price | $0.15 per 1M tokens | $0.02 / $0.13 per 1M tokens | free licence (MIT), but server CPU/RAM |
| Data / region | Vertex AI with in-region processing (e.g. Mumbai, EU, US); same Google account and agreement as 0018 | a second vendor and data agreement | stays on our servers |
| Worker memory | none (API) | none (API) | a large model (~0.6-1B parameters, sources differ): about 2+ GB RAM per worker, slow on CPU |

`gemini-embedding-2` (multimodal, 8,192 tokens) is still a preview and, on Vertex AI, offered on
the global endpoint only, so no regional processing yet: not for client data now.

## Proposal
1. **Model: `gemini-embedding-001` on Vertex AI** (regional, paid, not used for training), the
   same Google account, region and data agreement as the Gemini reader (0018). Free Gemini API
   only for public test documents, as in 0018.
2. **Vector size: 768, column `vector(768)`** with an HNSW cosine index per tenant partition
   (0004). The benchmark below found 768 as good as 1,536, so 768 by the rule set there: half
   the storage (~3 KB instead of ~6 KB per chunk) and a smaller, faster index. It is one of
   Google's recommended sizes and stays well under the 2,000 limit (`vector`, no `halfvec`).
3. **Task types:** chunks with `RETRIEVAL_DOCUMENT`, questions (B20) with `RETRIEVAL_QUERY`.
   Shortened vectors are normalised (unit length) before storing and before searching.
4. **Record the model on every chunk** (`embedding_model`, e.g. `gemini-embedding-001@768`), so
   a later model change can re-embed in the background and B20 can refuse mixed models.
5. **Engine behind one interface**, like the extraction engines (0007/0018):
   `EMBEDDING_ENGINE=gemini`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`; tests use a fake.

Cost example: ~2 chunks per page of ~500 tokens each → 100,000 pages a month ≈ 100M tokens
≈ **$15 a month**; questions add little (short texts).

## Benchmark before the migration (B16)
On our English and Hindi test documents (B15 set): ~40 questions with the chunk that answers
them; measure **recall@5** (is the right chunk in the top 5?) and time per chunk for:
`gemini-embedding-001` at 1,536 and at 768, and BGE-M3 as the private, free baseline
(CPU, one run only). Accept 1,536 unless 768 is as good (within ~2 points).

## Benchmark result (2026-12-15)
Tool: `services/ingestion_worker/ingestion/embedding/benchmark.py` (B16 part 1), on the texts
Gemini extracted in B15 (`hybrid-gemini`; DOCX from Docling): **46 questions, 277 chunks from 46
files** (generated English/Hindi set, real English documents, and one-page Spanish, French and
German test forms with a table and a scan each). A question counts as found when a chunk with
its answer is among the first results; every question searches all chunks of all files.

| Size | Recall@1 | Recall@5 | MRR | Seconds per chunk (20 per call, free tier) |
|---|---|---|---|---|
| 1,536 | 78% | 93% | 0.84 | 0.099 |
| 768 | 78% | 93% | 0.83 | 0.104 |

By question language (same at both sizes): English 94% in the top 5 (16 questions), Hindi 100%
(8), Spanish 100% (4), German 100% (4), French 75% (4; the miss was an ambiguous word), Hindi
question with English answer 100% (4), English question with a Spanish, French or German answer,
and Spanish to German / French to Spanish: all first (1 each).

- **768 = 1,536**, so 768 (proposal 2). BGE-M3 was left out (a new library and ~2+ GB RAM).
- **Weak spot: prices and numbers.** 7 of the 10 questions not answered first ask for a price
  in a table ("Which plan costs 290 INR?"); one was not in the first 10. This supports open
  question 1 (keywords + vectors) for B20.
- **Speed:** ~0.1 s per chunk, so a 100-page document (~200 chunks) needs ~20 s of embedding
  calls: inside the 1-minute target.
- Small test set: re-check with real client-like documents when B16 stores chunks; a size change
  later means re-embedding, which the `embedding_model` column allows.

**Arabic is out of scope for now** (team decision, 2026-12-15). Known problems if it comes back:
many Arabic PDFs keep their hidden text in reversed order and Gemini copied it instead of
reading the page; on a scan Gemini wrote the code `AR-2026-014` as `014-2026-AR`. Fix then:
send right-to-left pages to Gemini as pictures and ask for Latin codes as shown. The general
complex-script rule (Indic, Arabic, Hebrew, Thai pages to Gemini, 0018) stays.

## Open questions
1. Hybrid search (vectors + keywords, e.g. Postgres full-text) for product codes like
   "DeskJet 2800e", which embeddings alone can miss: B20 (Aarti).
2. Does B20 read the chunks itself or through the worker (0004/0015 open item)?
