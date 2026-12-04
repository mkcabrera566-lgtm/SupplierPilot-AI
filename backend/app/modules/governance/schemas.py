"""Governance schemas for budget ledger, LLM usage analytics, egress policy & audit logs (ADR-009, M4.2)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class TenantBudgetResponse(BaseModel):
    billing_period: str
    cap_usd: Decimal
    cap_tokens: int
    settled_usd: Decimal
    reserved_usd: Decimal
    settled_tokens: int
    reserved_tokens: int
    unknown_count: int = 0
    overage_frozen: bool
    updated_at: datetime


class UpdateBudgetRequest(BaseModel):
    billing_period: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    cap_usd: Decimal = Field(ge=0)
    cap_tokens: int = Field(ge=0)


class LlmUsageRow(BaseModel):
    attempt_id: UUID
    run_id: UUID | None = None
    provider: str
    model_version: str
    capability_tier: str
    reserved_usd: Decimal
    settled_usd: Decimal | None = None
    reserved_tokens: int
    settled_tokens: int | None = None
    status: str
    usage_status: str
    finish_reason: str | None = None
    created_at: datetime


class ReconcileUnknownRequest(BaseModel):
    actual_input_tokens: int = Field(default=0, ge=0)
    actual_output_tokens: int = Field(default=0, ge=0)
    note: str = Field(..., min_length=2, max_length=500)


class EgressPolicyResponse(BaseModel):
    data_egress_policy: Literal["private_network_only", "allow_configured"]
    allowed_providers: list[str]
    default_provider: str = "local_deterministic"
    default_model_version: str = "sp-audit-rules-v1"
    configured_endpoints: dict[str, dict] = Field(default_factory=dict)
    updated_at: datetime | None = None


class UpdateEgressPolicyRequest(BaseModel):
    data_egress_policy: Literal["private_network_only", "allow_configured"]
    allowed_providers: list[str] = Field(default_factory=lambda: ["local_deterministic", "openai_compatible"])
    default_provider: str = Field(default="local_deterministic", min_length=2, max_length=64)
    default_model_version: str = Field(default="sp-audit-rules-v1", min_length=2, max_length=128)
    provider_api_keys: dict[str, str] = Field(default_factory=dict)
    provider_base_urls: dict[str, str] = Field(default_factory=dict)


class AuditEventItem(BaseModel):
    occurred_at: datetime
    id: UUID
    actor_type: str | None = None
    actor_id: UUID | None = None
    action: str
    target_type: str
    target_id: UUID | None = None
    request_id: str | None = None
    payload_json: dict[str, Any] = Field(default_factory=dict)
