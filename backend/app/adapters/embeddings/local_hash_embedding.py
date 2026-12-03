"""Offline deterministic L2-normalized local embedding adapter (ADR-003, ADR-006)."""

from __future__ import annotations

import hashlib
import math
import struct
from uuid import UUID

from app.modules.rag.ports.embedding import SPACE_LOCAL_384_ID
from app.modules.rag.tokenizer import tokenize_bilingual


class LocalDeterministicEmbeddingAdapter:
    """Zero-network feature-hashing embedding adapter for local dev & offline tests.

    Produces stable, L2-normalized non-zero float vectors of arbitrary configured dimension
    (384/768/1024/1536) with real cosine overlap across Chinese and English audit terms.
    """

    def __init__(self, *, space_id: UUID = SPACE_LOCAL_384_ID, dimensions: int = 384) -> None:
        if not (1 <= dimensions <= 2000):
            raise ValueError(f"dimensions must be between 1 and 2000, got {dimensions}")
        self._space_id = space_id
        self._dimensions = dimensions

    @property
    def space_id(self) -> UUID:
        return self._space_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _embed_single(self, text: str) -> list[float]:
        vec = [0.0] * self._dimensions
        tokens = tokenize_bilingual(text)
        if not tokens:
            # Guarantee non-zero unit vector (PG trigger rejects zero vectors for cosine space)
            vec[0] = 1.0
            return vec

        for tok in tokens:
            digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
            bucket, sign_raw = struct.unpack("<II", digest)
            idx = bucket % self._dimensions
            sign = 1.0 if (sign_raw & 1) == 0 else -1.0
            weight = 1.5 if len(tok) >= 3 else 1.0
            vec[idx] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec))
        if norm <= 1e-12:
            vec[0] = 1.0
            return vec
        return [round(v / norm, 6) for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_single(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        return self._embed_single(query)
