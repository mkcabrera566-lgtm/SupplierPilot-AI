from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class DocumentParseSummary(BaseModel):
    parse_id: UUID
    parser_name: str
    parser_version: str
    ocr_model_version: str | None = None
    parse_status: str
    page_count: int = 0
    chunk_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    created_at: datetime
    completed_at: datetime | None = None


class DocumentVersionItem(BaseModel):
    id: UUID
    document_id: UUID
    version_number: int
    original_filename: str
    detected_mime: str | None
    byte_size: int
    content_sha256_hex: str
    upload_status: str
    created_at: datetime
    latest_parse_status: str | None = None
    latest_parse_id: UUID | None = None
    page_count: int | None = None
    latest_job_id: UUID | None = None
    latest_job_status: str | None = None


class DocumentItem(BaseModel):
    id: UUID
    supplier_id: UUID | None
    title: str
    doc_type: str | None
    legal_hold: bool
    created_at: datetime
    latest_version: DocumentVersionItem | None = None


class DocumentDetailResponse(BaseModel):
    id: UUID
    supplier_id: UUID | None
    title: str
    doc_type: str | None
    legal_hold: bool
    created_at: datetime
    versions: list[DocumentVersionItem] = Field(default_factory=list)
    parses: list[DocumentParseSummary] = Field(default_factory=list)


class ParsedChunkView(BaseModel):
    chunk_id: UUID
    parent_chunk_id: UUID | None = None
    ordinal: int
    node_type: str
    content: str
    provenance: dict
    ocr_confidence: float | None = None


class ParsedStructureResponse(BaseModel):
    document_id: UUID
    version_id: UUID
    parse_id: UUID | None = None
    parse_status: str
    parser_name: str | None = None
    parser_version: str | None = None
    ocr_model_version: str | None = None
    page_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    pages: list[dict] = Field(default_factory=list)
    tables: list[dict] = Field(default_factory=list)
    chunks: list[ParsedChunkView] = Field(default_factory=list)


class ReparseResponse(BaseModel):
    document_id: UUID
    version_id: UUID
    job_id: UUID
    status: str


class UploadDocumentResponse(BaseModel):
    document_id: UUID
    version_id: UUID
    version_number: int
    byte_size: int
    content_sha256_hex: str
    detected_mime: str
    upload_status: str
    job_id: UUID | None = None
    dedup_hint_existing_versions: int = 0
