from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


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


class DocumentItem(BaseModel):
    id: UUID
    supplier_id: UUID | None
    title: str
    doc_type: str | None
    legal_hold: bool
    created_at: datetime
    latest_version: DocumentVersionItem | None = None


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
