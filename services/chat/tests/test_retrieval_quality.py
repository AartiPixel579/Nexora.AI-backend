"""Retrieval quality with REAL Gemini embeddings (B20 "Done when": for a test set of
questions the right chunks come back). Not run in CI: it needs GEMINI_API_KEY (free tier is
fine: the test set is made up, retrieval/testset/help_centre.json).

    pytest -m quality -s tests/test_retrieval_quality.py

Prints one line per question (rank of the right chunk, best similarity) and the similarity
range of off-topic questions, to tune RETRIEVAL_MIN_SIMILARITY (decision 0020).
"""

import json
import os
import uuid
from collections import defaultdict
from pathlib import Path

import pytest
from django.conf import settings
from django.test import override_settings

from retrieval.embedder import DOCUMENT, GeminiEmbedder
from retrieval.search import search
from tests.conftest import activate, add_chunk

pytestmark = [
    pytest.mark.quality,
    pytest.mark.django_db(transaction=True, databases=["default", "knowledge"]),
    pytest.mark.usefixtures("knowledge"),
    pytest.mark.skipif(
        not os.environ.get("GEMINI_API_KEY") and os.environ.get("GEMINI_USE_VERTEX") != "true",
        reason="needs GEMINI_API_KEY (or Vertex AI) for real embeddings",
    ),
]

TEST_SET = Path(settings.BASE_DIR) / "retrieval" / "testset" / "help_centre.json"
TOP = 3  # the right chunk must be among the first 3


def test_the_right_chunks_come_back_in_every_language():
    data = json.loads(TEST_SET.read_text(encoding="utf-8"))
    embedder = GeminiEmbedder(timeout_seconds=30, retries=3)
    tenant, source_id = uuid.uuid4(), uuid.uuid4()
    names = list(data["chunks"])
    vectors = embedder.embed([data["chunks"][n] for n in names], DOCUMENT)
    chunk_name = {
        add_chunk(tenant, data["chunks"][n], v, source_id=source_id, chunk_index=i): n
        for i, (n, v) in enumerate(zip(names, vectors, strict=True))
    }
    activate(tenant, source_id)

    hits, misses, right_similarities = defaultdict(int), [], []
    with override_settings(RETRIEVAL_MIN_SIMILARITY=-1.0):  # see every rank, judge below
        for q in data["questions"]:
            result = search(tenant, q["text"], embedder=embedder)
            ranked = [chunk_name[c.id] for c in result.chunks]
            rank = ranked.index(q["answer"]) + 1 if q["answer"] in ranked else None
            right = next((c for c in result.chunks if chunk_name[c.id] == q["answer"]), None)
            if rank is not None and rank <= TOP:
                hits[q["lang"]] += 1
                if right.similarity is not None:
                    right_similarities.append(right.similarity)
            else:
                misses.append((q["lang"], q["text"], q["answer"], ranked[:TOP]))
            print(f"{q['lang']}  rank {rank}  best {result.best_similarity:.3f}  {q['text']}")

        off_topic = [search(tenant, q["text"], embedder=embedder) for q in data["off_topic"]]

    off_best = [r.best_similarity for r in off_topic]
    print(f"\nright chunk similarity: min {min(right_similarities):.3f}")
    print(f"off-topic best similarity: max {max(off_best):.3f}  {[round(s, 3) for s in off_best]}")
    print(f"RETRIEVAL_MIN_SIMILARITY now: {settings.RETRIEVAL_MIN_SIMILARITY}")
    total = len(data["questions"])
    found = sum(hits.values())
    print(f"right chunk in top {TOP}: {found}/{total}; misses: {misses}")

    assert found / total >= 0.9, misses
    # With the real threshold, off-topic questions must find nothing
    assert all(s < settings.RETRIEVAL_MIN_SIMILARITY for s in off_best), off_best
