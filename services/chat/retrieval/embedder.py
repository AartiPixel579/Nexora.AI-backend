"""Questions to vectors, exactly like the worker embeds chunks (decision 0017; B20).

- Model `gemini-embedding-001`, 768 dimensions, task type RETRIEVAL_QUERY (chunks are
  RETRIEVAL_DOCUMENT), normalised to length 1. Chunks store the label
  `gemini-embedding-001@768`; search() only compares vectors with the same label.
- Keys as in decision 0018: GEMINI_API_KEY (free tier: fake/public test data only), or
  Vertex AI with GEMINI_USE_VERTEX=true, GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION.
- A chat user is waiting, so only one short retry; then EmbeddingUnavailable (the chat flow
  decides what to tell the user).
- The question must already have gone through the privacy layers (the caller's job, B21).
"""

from __future__ import annotations

import logging
import math
import os
import time

logger = logging.getLogger(__name__)

MODEL = "gemini-embedding-001"
DIMENSIONS = 768
LABEL = f"{MODEL}@{DIMENSIONS}"  # as stored with every chunk (worker: ingestion/indexing.py)
QUERY = "RETRIEVAL_QUERY"
DOCUMENT = "RETRIEVAL_DOCUMENT"  # only for the quality test (tests/test_retrieval_quality.py)
RETRY_CODES = {429, 500, 502, 503, 504}


class EmbeddingUnavailable(Exception):
    """The question could not be turned into a vector right now."""


class GeminiEmbedder:
    label = LABEL

    def __init__(self, client=None, timeout_seconds: float = 10.0, retries: int = 1):
        self._client = client  # tests pass a fake client
        self.timeout_seconds = timeout_seconds
        self.retries = retries

    def embed(self, texts: list[str], task_type: str = QUERY) -> list[list[float]]:
        from google.genai import errors, types

        config = types.EmbedContentConfig(task_type=task_type, output_dimensionality=DIMENSIONS)
        for attempt in range(self.retries + 1):
            try:
                response = self._get_client().models.embed_content(
                    model=MODEL, contents=texts, config=config
                )
            except errors.APIError as exc:
                if exc.code not in RETRY_CODES or attempt == self.retries:
                    logger.warning("Gemini embeddings answered %s", exc.code)
                    raise EmbeddingUnavailable("The embedding service is not available.") from exc
            except Exception as exc:
                if not is_network_error(exc):
                    raise
                if attempt == self.retries:
                    logger.warning("Gemini embeddings not reachable: %s", type(exc).__name__)
                    raise EmbeddingUnavailable("The embedding service is not reachable.") from exc
            else:
                vectors = [list(e.values) for e in (response.embeddings or [])]
                if len(vectors) != len(texts) or any(len(v) != DIMENSIONS for v in vectors):
                    raise EmbeddingUnavailable("The embedding service gave an unexpected answer.")
                return [normalise(v) for v in vectors]
            time.sleep(1)
        raise EmbeddingUnavailable("The embedding service is not available.")

    def embed_question(self, question: str) -> list[float]:
        return self.embed([question], QUERY)[0]

    def _get_client(self):
        if self._client is None:
            from google import genai
            from google.genai import types

            http_options = types.HttpOptions(timeout=int(self.timeout_seconds * 1000))
            if os.environ.get("GEMINI_USE_VERTEX", "").lower() in {"1", "true", "yes"}:
                self._client = genai.Client(
                    vertexai=True,
                    project=os.environ.get("GOOGLE_CLOUD_PROJECT") or None,
                    location=os.environ.get("GOOGLE_CLOUD_LOCATION") or None,
                    http_options=http_options,
                )
            else:
                key = os.environ.get("GEMINI_API_KEY", "").strip()
                if not key:
                    raise EmbeddingUnavailable(
                        "GEMINI_API_KEY is not set (or set GEMINI_USE_VERTEX=true)."
                    )
                self._client = genai.Client(api_key=key, http_options=http_options)
        return self._client


def is_network_error(exc: Exception) -> bool:
    """Timeouts and connection problems of the HTTP client (or the OS), as in the worker."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return type(exc).__module__.split(".")[0] in {"httpx", "httpx2", "httpcore", "httpcore2"}


def normalise(vector: list[float]) -> list[float]:
    """Length 1, so cosine similarity is a plain dot product."""
    length = math.sqrt(sum(x * x for x in vector))
    if length == 0:
        raise EmbeddingUnavailable("The embedding service returned an empty vector.")
    return [x / length for x in vector]
