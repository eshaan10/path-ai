"""Embedding providers.

Voyage's code-oriented model is the real provider. A deterministic local
embedder stands in when no API key is configured, so ingestion, storage, and
ranking stay testable offline — it is lexical, not semantic, and is never a
substitute for Voyage in evaluation.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from collections import deque
from typing import Protocol, runtime_checkable

from backend.config import settings

log = logging.getLogger(__name__)


@runtime_checkable
class Embedder(Protocol):
    name: str
    dimension: int

    def embed_documents(self, texts: list[str], on_progress=None) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class _RateLimiter:
    """Rolling-window limiter for requests/min and tokens/min.

    Voyage accounts without a payment method are capped hard (3 RPM / 10K TPM),
    and exceeding either returns an error rather than queueing, so the client
    has to pace itself.
    """

    def __init__(self, rpm: int, tpm: int):
        self.rpm = rpm
        self.tpm = tpm
        self._events: deque[tuple[float, int]] = deque()  # (timestamp, tokens)

    def _prune(self, now: float) -> None:
        while self._events and now - self._events[0][0] >= 60.0:
            self._events.popleft()

    def acquire(self, tokens: int) -> None:
        while True:
            now = time.monotonic()
            self._prune(now)
            used_requests = len(self._events)
            used_tokens = sum(t for _, t in self._events)
            if used_requests < self.rpm and used_tokens + tokens <= self.tpm:
                self._events.append((now, tokens))
                return
            # Wait until the oldest event ages out of the window.
            sleep_for = max(0.25, 60.0 - (now - self._events[0][0]) + 0.25)
            log.info("voyage rate limit reached; sleeping %.1fs", sleep_for)
            time.sleep(sleep_for)


class VoyageEmbedder:
    """Voyage AI embeddings via `voyage-code-3`.

    Voyage distinguishes document and query inputs, and using the right
    `input_type` for each side measurably improves retrieval, so the two
    methods are not interchangeable.
    """

    def __init__(self, api_key: str, model: str | None = None, dimension: int | None = None):
        import voyageai

        self.client = voyageai.Client(api_key=api_key)
        self.name = model or settings.embedding_model
        self.dimension = dimension or settings.embedding_dimension
        self._limiter = _RateLimiter(settings.embedding_rpm, settings.embedding_tpm)

    def _count_tokens(self, texts: list[str]) -> int:
        try:
            return self.client.count_tokens(texts, model=self.name)
        except Exception:
            # Local tokenizer unavailable; ~4 chars/token is close enough to pace.
            return sum(len(t) for t in texts) // 4

    def _batches(self, texts: list[str]) -> list[list[str]]:
        """Group texts so no request exceeds the per-request token budget."""
        # Bounded by BOTH the per-minute budget and the per-request ceiling —
        # a large TPM allowance does not permit an oversized single request.
        budget = max(1000, min(settings.embedding_max_request_tokens,
                               int(settings.embedding_tpm * 0.8)))
        batches: list[list[str]] = []
        current: list[str] = []
        current_tokens = 0

        for text in texts:
            tokens = self._count_tokens([text])
            if current and (
                current_tokens + tokens > budget or len(current) >= settings.embedding_batch_size
            ):
                batches.append(current)
                current, current_tokens = [], 0
            current.append(text)
            current_tokens += tokens
        if current:
            batches.append(current)
        return batches

    def _request(self, batch: list[str], input_type: str, tokens: int):
        import voyageai.error

        for attempt in range(6):
            self._limiter.acquire(tokens)
            try:
                return self.client.embed(
                    batch,
                    model=self.name,
                    input_type=input_type,
                    output_dimension=self.dimension,
                    truncation=True,
                )
            except voyageai.error.RateLimitError:
                backoff = min(60.0, 5.0 * (2**attempt))
                log.warning("voyage rate limited; retrying in %.0fs", backoff)
                time.sleep(backoff)
        raise RuntimeError("voyage embed failed after repeated rate limiting")

    def _embed(self, texts: list[str], input_type: str, on_progress=None) -> list[list[float]]:
        vectors: list[list[float]] = []
        batches = self._batches(texts)
        for index, batch in enumerate(batches, start=1):
            tokens = self._count_tokens(batch)
            log.info("voyage batch %d/%d (%d texts, ~%d tokens)", index, len(batches), len(batch), tokens)
            vectors.extend(self._request(batch, input_type, tokens).embeddings)
            if on_progress:
                on_progress(len(vectors))
        return vectors

    def embed_documents(self, texts: list[str], on_progress=None) -> list[list[float]]:
        return self._embed(texts, "document", on_progress) if texts else []

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], "query")[0]


class HashingEmbedder:
    """Deterministic hashed bag-of-tokens vectors — offline fallback only.

    Captures lexical overlap and nothing else. Present so the pipeline runs
    without network access; it cannot represent meaning.
    """

    name = "hashing-fallback"

    def __init__(self, dimension: int | None = None):
        self.dimension = dimension or settings.embedding_dimension

    def _tokenize(self, text: str) -> list[str]:
        # Split identifiers so `computeDeadlines` also yields `compute`/`deadlines`.
        raw = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text.lower())
        tokens: list[str] = []
        for token in raw:
            tokens.append(token)
            tokens.extend(p for p in re.split(r"_|(?<=[a-z])(?=[A-Z])", token) if len(p) > 2)
        return tokens

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for token in self._tokenize(text):
            digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(v * v for v in vector))
        return [v / norm for v in vector] if norm else vector

    def embed_documents(self, texts: list[str], on_progress=None) -> list[list[float]]:
        vectors = [self._vector(t) for t in texts]
        if on_progress:
            on_progress(len(vectors))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


def get_embedder() -> Embedder:
    """The configured provider: Voyage when a key exists, else the fallback."""
    if settings.has_voyage:
        return VoyageEmbedder(settings.voyage_api_key)  # type: ignore[arg-type]
    log.warning(
        "No Voyage API key configured (VOYAGE_API_KEY); falling back to the "
        "lexical hashing embedder. Retrieval quality will not be representative."
    )
    return HashingEmbedder()
