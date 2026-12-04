"""Pydantic schemas for HITL Approval Queue, Package, SoD Grants & Decision API (ADR-007, ADR-010)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ApprovalQueueItem(BaseModel):
    approval_id: UUID
    run_id: UUID
    project_id: UUID
    project_title: str
    supplier_name: str
    gate_revision: int
    status: str
    overall_score: Decimal | None = None
    risk_tier: str | None = None
    content_digest_hex: str
    initiator_user_id: UUID
    substantive_editor_ids: list[UUID] = Field(default_factory=list)
    can_current_user_approve: bool = True
    sod_block_reason: str | None = None
    created_at: datetime


class ApprovalCitationView(BaseModel):
    citation_id: UUID
    document_id: UUID
    document_version_id: UUID
    original_filename: str
    parse_id: UUID
    chunk_id: UUID
    citation_kind: str
    server_excerpt: str
    verification_status: str
    anchor_json: dict
    verification_detail: dict = Field(default_factory=dict)
    redacted: bool = False


class ApprovalFindingView(BaseModel):
    finding_id: UUID
    checklist_item_id: UUID
    item_code: str
    item_title: str
    ai_verdict: str
    final_verdict: str
    ai_severity: str
    final_severity: str
    retrieval_status: str | None = None
    citation_verification_status: str | None = None
    evidence_coverage_status: str | None = None
    title: str
    summary: str
    is_human_overridden: bool
    override_notes: str | None = None
    attestation_id: UUID | None = None
    visual_review_confirmed_by: UUID | None = None
    visual_review_crop_ref: dict | None = None
    citations: list[ApprovalCitationView] = Field(default_factory=list)


class ApprovalDetailResponse(ApprovalQueueItem):
    summary: dict = Field(default_factory=dict)
    consistency_warnings: list[str] = Field(default_factory=list)
    visual_confirmations: list[dict] = Field(default_factory=list)
    findings: list[ApprovalFindingView] = Field(default_factory=list)
    decision: dict | None = None


class FindingEditInput(BaseModel):
    finding_id: UUID
    final_verdict: Literal["pass", "fail", "partial", "needs_review"]
    final_severity: Literal["critical", "major", "minor", "observation"]
    override_notes: str = Field(min_length=1, max_length=2000)


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "approve_with_edits", "reject"]
    content_digest_hex: str = Field(min_length=64, max_length=64)
    comment: str = Field(default="", max_length=4000)
    edits: list[FindingEditInput] = Field(default_factory=list)
    sod_exception_ref: str | None = Field(default=None, max_length=128)


class ApprovalDecisionResponse(BaseModel):
    decision_id: UUID | None = None
    approval_id: UUID
    run_id: UUID
    gate_revision: int
    decision: str
    decided_by: UUID
    sod_policy_version: str
    degraded_strict_sod: bool = False
    resume_job_id: UUID | None = None
    idempotent_replay: bool = False
    requires_independent_approval: bool = False
    superseded_by_approval_id: UUID | None = None
    new_content_digest_hex: str | None = None
    decided_at: datetime


class GrantSodExceptionRequest(BaseModel):
    grantee_user_id: UUID
    reason: str = Field(min_length=5, max_length=1000)
    ttl_minutes: int = Field(default=60, ge=5, le=1440)


class SodExceptionGrantResponse(BaseModel):
    grant_id: UUID
    approval_id: UUID
    run_id: UUID
    gate_revision: int
    content_digest_hex: str
    grantee_user_id: UUID
    granted_by_user_id: UUID
    reason: str
    expires_at: datetime
