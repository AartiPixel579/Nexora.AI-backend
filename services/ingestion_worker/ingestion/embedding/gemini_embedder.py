"""Gemini text embeddings (decision 0017; B16 - Kiran).

- Model `gemini-embedding-001`, vectors shortened to `dimensions` (1536 by default, see 0017)
  and normalised to length 1 (Google returns only the 3072 version normalised).
- Chunks are embedded with the task type RETRIEVAL_DOCUMENT, questions with RETRIEVAL_QUERY:
  B20 must embed questions with the same model, size and task type.
- Several texts per call (`batch_size`). On Vertex AI this model takes one text per call:
  use batch_size=1 there.
- "Too many requests", "service unavailable", timeouts and network errors are retried, after
  the pause Gemini asks for or 5, 10, 20, 40, 60 seconds (as in the Gemini reader, 0018).
- Keys as in 0018: GEMINI_API_KEY (free tier: public test documents only), or Vertex AI with
  GEMINI_USE_VERTEX=true, GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION (production).
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass

from ingestion.extraction.gemini_engine import (
    RETRY_CODES,
    GeminiEngine,
    _is_network_error,
    _message,
    _retry_delay,
)

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-embedding-001"
DEFAULT_DIMENSIONS = 1536
DOCUMENT = "RETRIEVAL_DOCUMENT"
QUERY = "RETRIEVAL_QUERY"


class EmbeddingError(Exception):
    """The embedding service could not embed the texts."""


@dataclass
class EmbeddingStats:
    calls: int = 0
    texts: int = 0
    characters: int = 0
    seconds: float = 0.0  # answering calls only, no pauses or retries


class GeminiEmbedder:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        dimensions: int = DEFAULT_DIMENSIONS,
        batch_size: int = 20,
        min_seconds_between_calls: float = 0.0,
        max_retries: int = 5,
        client=None,
    ):
        self.model = model
        self.dimensions = int(dimensions)
        self.batch_size = max(1, int(batch_size))
        self.min_interval = float(min_seconds_between_calls)
        self.max_retries = int(max_retries)
        self.stats = EmbeddingStats()
        self._client = client  # tests pass a fake client
        self._last_call: float | None = None

    @property
    def label(self) -> str:
        """Stored with every chunk (0017), e.g. gemini-embedding-001@1536."""
        return f"{self.model}@{self.dimensions}"

    def embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            vectors.extend(normalise(v) for v in self._call(batch, task_type))
        return vectors

    def _call(self, texts: list[str], task_type: str) -> list[list[float]]:
        from google.genai import errors, types

        client = self._get_client()
        config = types.EmbedContentConfig(
            task_type=task_type, output_dimensionality=self.dimensions
        )
        for attempt in range(self.max_retries + 1):
            self._wait_for_turn()
            started = time.perf_counter()
            try:
                response = client.models.embed_content(
                    model=self.model, contents=texts, config=config
                )
            except errors.APIError as exc:
                if exc.code not in RETRY_CODES:
                    logger.warning("Gemini embeddings answered %s: %s", exc.code, _message(exc))
                    raise EmbeddingError("The embedding service is not available.") from exc
                problem = f"answered {exc.code} ({_message(exc)})"
                pause = _retry_delay(exc, attempt)
            except Exception as exc:
                if not _is_network_error(exc):
                    raise
                problem, pause = type(exc).__name__, min(60, 5 * 2**attempt)
            else:
                vectors = [list(e.values) for e in (response.embeddings or [])]
                if len(vectors) != len(texts) or any(len(v) != self.dimensions for v in vectors):
                    raise EmbeddingError("The embedding service gave an unexpected answer.")
                self.stats.calls += 1
                self.stats.texts += len(texts)
                self.stats.characters += sum(len(t) for t in texts)
                self.stats.seconds += time.perf_counter() - started
                return vectors
            if attempt == self.max_retries:
                break
            logger.warning(
                "Gemini embeddings %s; retry %s of %s in %ss",
                problem, attempt + 1, self.max_retries, pause,
            )  # fmt: skip
            time.sleep(pause)
        raise EmbeddingError("The embedding service is not available.")

    def _wait_for_turn(self) -> None:
        if self._last_call is not None:
            wait = self._last_call + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        self._last_call = time.monotonic()

    def _get_client(self):
        if self._client is None:
            # The same keys and Vertex settings as the Gemini reader (0018)
            self._client = GeminiEngine()._get_client()
        return self._client


def normalise(vector: list[float]) -> list[float]:
    """Length 1, so cosine similarity is a plain dot product."""
    length = math.sqrt(sum(x * x for x in vector))
    if length == 0:
        raise EmbeddingError("The embedding service returned an empty vector.")
    return [x / length for x in vector]
