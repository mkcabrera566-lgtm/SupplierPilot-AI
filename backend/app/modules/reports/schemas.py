"""Pydantic schemas for audit report listing and export endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ReportItemResponse(BaseModel):
    id: UUID
    run_id: UUID
    report_revision: int
    approval_decision_id: UUID
    format: Literal["json", "pdf", "xlsx"]
    content_sha256_hex: str
    signed_digest_sha256_hex: str | None = None
    renderer_version: str
    byte_size: int
    mime_type: str
    filename: str
    created_by: UUID | None = None
    created_at: datetime


class ExportReportRequest(BaseModel):
    format: Literal["pdf", "xlsx"] = Field(..., description="Target export format")
    report_revision: int | None = Field(
        default=None,
        ge=1,
        description="Approved report revision to render (defaults to latest approved revision)",
    )
