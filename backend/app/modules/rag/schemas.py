"""Pydantic request/response schemas for scoped 3-track hybrid search (ADR-006)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class HybridSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=10, ge=1, le=50)
    document_version_ids: list[UUID] | None = None
    space_id: UUID | None = None
    include_parent: bool = True
    enable_reranker: bool = True


class SearchHitItem(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_title: str
    document_version_id: UUID
    version_number: int
    original_filename: str
    parse_id: UUID
    ordinal: int
    node_type: str
    content: str
    parent_chunk_id: UUID | None = None
    parent_content: str | None = None
    provenance: dict
    ocr_confidence: float | None = None
    rrf_score: float
    matched_tracks: list[Literal["exact_identifier", "lexical", "vector"]]
    identifier_matches: list[str] = Field(default_factory=list)
    lexical_score: float | None = None
    vector_similarity: float | None = None


class HybridSearchResponse(BaseModel):
    project_id: UUID
    query: str
    retrieval_status: Literal["complete", "degraded", "failed"]
    search_strategy: Literal["exact_cosine", "hnsw_iterative", "lexical_only"]
    reranker_status: Literal["applied", "reranker_skipped", "disabled"]
    authorized_chunk_count: int
    space_id: UUID | None = None
    config_version: str = "rag-rrf-v1"
    warnings: list[str] = Field(default_factory=list)
    hits: list[SearchHitItem] = Field(default_factory=list)


class ChunkDetailResponse(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_title: str
    document_version_id: UUID
    version_number: int
    parse_id: UUID
    ordinal: int
    node_type: str
    content: str
    parent_chunk_id: UUID | None = None
    parent_content: str | None = None
    provenance: dict
    ocr_confidence: float | None = None
