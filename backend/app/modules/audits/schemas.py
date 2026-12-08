from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

SeverityLevel = Literal["critical", "major", "minor", "observation"]
ProjectStatus = Literal["draft", "active", "in_review", "completed", "archived"]


class ChecklistTemplateItemInput(BaseModel):
    item_code: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    requirement_text: str = Field(min_length=1, max_length=4000)
    weight: Decimal = Field(default=Decimal("10.00"), ge=0, le=100)
    severity_default: SeverityLevel = "major"
    allow_missing_evidence_fail: bool = False
    required_doc_types: list[str] = Field(default_factory=list)


class AuditTemplateCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    version: int = Field(default=1, ge=1)
    standard_code: str | None = Field(default=None, max_length=64)
    scoring_rules_version: str = Field(default="v1", max_length=32)
    items: list[ChecklistTemplateItemInput] = Field(min_length=1)


class AuditTemplateItem(BaseModel):
    id: UUID
    name: str
    version: int
    standard_code: str | None
    scoring_rules_version: str | None
    items: list[ChecklistTemplateItemInput]
    is_active: bool
    created_at: datetime


class AuditProjectCreateRequest(BaseModel):
    supplier_id: UUID
    template_id: UUID | None = None
    title: str = Field(min_length=1, max_length=255)
    org_unit: str | None = Field(default=None, max_length=128)
    due_date: date | None = None


class ChecklistItemResponse(BaseModel):
    id: UUID
    item_code: str
    title: str
    requirement_text: str
    weight: Decimal | None
    severity_default: str | None
    allow_missing_evidence_fail: bool
    required_doc_types: list[str]
    rule_version: str
    ordinal: int | None


class LinkedDocumentVersionResponse(BaseModel):
    document_version_id: UUID
    document_id: UUID
    title: str
    version_number: int
    original_filename: str
    upload_status: str
    link_status: str
    added_at: datetime


class AuditProjectItem(BaseModel):
    id: UUID
    supplier_id: UUID
    supplier_name: str
    template_id: UUID | None
    title: str
    status: str
    org_unit: str | None
    due_date: date | None
    created_at: datetime
    updated_at: datetime


class AuditProjectDetail(AuditProjectItem):
    checklist_items: list[ChecklistItemResponse]
    linked_documents: list[LinkedDocumentVersionResponse]


class ProjectMemberUpsertRequest(BaseModel):
    user_id: UUID
    project_role: Literal["manager", "auditor", "reviewer", "viewer"]


class ProjectMemberResponse(BaseModel):
    project_id: UUID
    user_id: UUID
    project_role: str
    granted_at: datetime


class MemberCandidateItem(BaseModel):
    user_id: UUID
    display_name: str
    role_label: str
    project_role: str | None = None


class QuickSetupProjectRequest(BaseModel):
    target_name: str = Field(..., min_length=1, max_length=200)
    project_title: str = Field(..., min_length=1, max_length=200)
    supplier_id: UUID | None = None
    template_id: UUID | None = None
    custom_items: list[ChecklistTemplateItemInput] | None = None
    reviewer_user_id: UUID | None = None
    category: str | None = Field(default=None, max_length=120)

    @model_validator(mode="after")
    def _validate_checklist_source(self) -> QuickSetupProjectRequest:
        if self.custom_items is not None:
            if len(self.custom_items) == 0:
                raise ValueError("custom_items must contain at least one checklist item when provided")
            if self.template_id is not None:
                raise ValueError("Cannot specify both template_id and custom_items simultaneously")
        return self


class ProjectPurgeResponse(BaseModel):
    project_id: UUID
    deleted_documents: int
    deleted_versions: int
    deleted_parses: int
    deleted_reports: int
    deleted_storage_objects: int
    failed_storage_keys: list[str]
