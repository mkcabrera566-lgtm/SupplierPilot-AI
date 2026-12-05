"""Pydantic schemas for CAPA actions, evidence submissions, and independent review."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class CreateCapaRequest(BaseModel):
    run_id: UUID
    report_id: UUID
    finding_id: UUID
    title: str = Field(..., min_length=2, max_length=255)
    description: str = Field(default="", max_length=4000)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    assignee_user_id: UUID
    due_date: date | None = None


class SubmitCapaEvidenceRequest(BaseModel):
    summary: str = Field(..., min_length=3, max_length=4000)
    evidence_version_ids: list[UUID] = Field(default_factory=list, max_length=20)
    evidence_notes: dict[str, str] = Field(default_factory=dict)


class ReviewCapaRequest(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = Field(..., min_length=2, max_length=2000)
    expected_submission_id: UUID | None = None


class CapaEvidenceItem(BaseModel):
    document_version_id: UUID | None = None
    document_id: UUID | None = None
    document_title: str
    original_filename: str
    version_number: int
    note: str = ""
    attached_at: datetime
    redacted: bool = False


class CapaSubmissionItem(BaseModel):
    id: UUID
    submission_number: int
    submitted_by: UUID
    summary: str
    review_status: Literal["pending", "approved", "rejected"]
    reviewed_by: UUID | None = None
    reviewed_at: datetime | None = None
    review_comment: str | None = None
    created_at: datetime
    evidence: list[CapaEvidenceItem] = Field(default_factory=list)


class CapaActionItem(BaseModel):
    id: UUID
    project_id: UUID
    run_id: UUID
    report_id: UUID
    finding_id: UUID
    checklist_code: str | None = None
    checklist_title: str | None = None
    title: str
    description: str
    severity: Literal["low", "medium", "high", "critical"]
    status: Literal["open", "submitted", "rejected", "closed"]
    assignee_user_id: UUID
    created_by: UUID
    due_date: date | None = None
    latest_submission_id: UUID | None = None
    closed_by: UUID | None = None
    closed_at: datetime | None = None
    closure_comment: str | None = None
    created_at: datetime
    updated_at: datetime
    can_current_user_close: bool = False
    sod_block_reason: str | None = None


class CapaDetailResponse(CapaActionItem):
    submissions: list[CapaSubmissionItem] = Field(default_factory=list)
