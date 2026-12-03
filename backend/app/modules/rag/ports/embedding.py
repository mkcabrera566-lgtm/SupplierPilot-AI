"""EmbeddingPort and RerankerPort interfaces (ADR-003, ADR-006)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

SPACE_LOCAL_384_ID = UUID("01900000-0000-7000-8000-000000000384")
SPACE_BGE_1024_ID = UUID("01900000-0000-7000-8000-000000001024")
SPACE_OPENAI_1536_ID = UUID("01900000-0000-7000-8000-000000001536")


class EmbeddingPort(Protocol):
    @property
    def space_id(self) -> UUID: ...

    @property
    def dimensions(self) -> int: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, query: str) -> list[float]: ...


@dataclass(frozen=True)
class RerankCandidate:
    chunk_id: UUID
    content: str
    initial_score: float


@dataclass(frozen=True)
class RerankScore:
    chunk_id: UUID
    score: float


class RerankerPort(Protocol):
    def rerank(self, query: str, candidates: list[RerankCandidate], *, top_k: int) -> list[RerankScore]: ...
