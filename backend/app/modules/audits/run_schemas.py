"""Pydantic schemas for Audit Runs, 4D Evaluations, Findings, Visual Confirmation, Attestations & Overrides (ADR-006/007)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class StartAuditRunRequest(BaseModel):
    budget_cap_usd: Decimal = Field(default=Decimal("25.000000"), ge=0)
    budget_cap_tokens: int = Field(default=500000, ge=1000)
    model_config_version: str = Field(default="local-v1", max_length=64)
    readiness_mode: Literal["strict", "allow_degraded"] = "strict"


class ChecklistEvaluationItem(BaseModel):
    id: UUID
    checklist_item_id: UUID
    item_code: str
    item_title: str
    evaluation_revision: int
    status: str
    retrieval_status: str | None = None
    citation_verification_status: str | None = None
    evidence_coverage_status: str | None = None
    business_verdict: str | None = None
    severity: str | None = None
    rationale: str | None = None
    recommended_capa: str | None = None
    attempt: int = 0
    generation: int = 0


class AuditRunSummary(BaseModel):
    id: UUID
    project_id: UUID
    status: str
    graph_version: str
    state_schema_version: str
    rules_version: str
    model_config_version: str
    evaluation_revision: int
    gate_revision: int
    overall_score: Decimal | None = None
    risk_tier: str | None = None
    settled_usd: Decimal
    reserved_usd: Decimal
    settled_tokens: int
    reserved_tokens: int
    overage_frozen: bool
    initiated_by: UUID
    created_at: datetime
    completed_at: datetime | None = None
    job_id: UUID | None = None


class CertificateConflictEvidence(BaseModel):
    document_id: UUID
    document_version_id: UUID
    original_filename: str
    expiry_date: str
    kind: Literal["pdf", "spreadsheet", "docx"]
    raw_date: str | None = None
    anchor: dict | None = None
    sheet_name: str | None = None
    cell: str | None = None


class CertificateConflict(BaseModel):
    certificate_id: str
    message: str
    evidence: list[CertificateConflictEvidence]


class AuditRunDetailResponse(AuditRunSummary):
    snapshot_seq: int = 0
    consistency_warnings: list[str] = Field(default_factory=list)
    certificate_conflicts: list[CertificateConflict] = Field(default_factory=list)
    frozen_manifest: dict = Field(default_factory=dict)
    evaluations: list[ChecklistEvaluationItem] = Field(default_factory=list)
    pending_approval_id: UUID | None = None
    report_ids: list[UUID] = Field(default_factory=list)


class RunCitationItem(BaseModel):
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


class RunFindingItem(BaseModel):
    finding_id: UUID
    checklist_item_id: UUID
    item_code: str
    item_title: str
    evaluation_id: UUID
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
    overridden_by: UUID | None = None
    attestation_id: UUID | None = None
    visual_review_confirmed_by: UUID | None = None
    visual_review_crop_ref: dict | None = None
    citations: list[RunCitationItem] = Field(default_factory=list)


class FindingOverrideRequest(BaseModel):
    final_verdict: Literal["pass", "fail", "partial", "needs_review"]
    final_severity: Literal["critical", "major", "minor", "observation"]
    override_notes: str = Field(min_length=1, max_length=2000)


class VisualReviewConfirmRequest(BaseModel):
    document_version_id: UUID
    page: int = Field(ge=1)
    bbox: list[float] = Field(min_length=4, max_length=4)
    confirmed_verdict: Literal["pass", "fail", "partial", "needs_review"]
    confirmed_severity: Literal["critical", "major", "minor", "observation"]
    notes: str = Field(min_length=3, max_length=2000)


class MissingEvidenceAttestationRequest(BaseModel):
    checklist_item_id: UUID
    notes: str = Field(min_length=5, max_length=2000)
    search_review_summary: str = Field(default="", max_length=2000)
    confirm_empty_manifest: bool = False


class MissingEvidenceAttestationResponse(BaseModel):
    id: UUID
    run_id: UUID
    checklist_item_id: UUID
    evaluation_revision: int
    manifest_hash_hex: str
    rule_version: str
    required_doc_types: list[str] = Field(default_factory=list)
    coverage_summary: dict
    search_review_summary: str
    attested_by: UUID
    attested_at: datetime
    notes: str
