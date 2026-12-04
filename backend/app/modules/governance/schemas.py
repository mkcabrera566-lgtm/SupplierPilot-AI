"""Governance schemas for budget ledger, LLM usage analytics, and egress policy (ADR-009)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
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


class EgressPolicyResponse(BaseModel):
    data_egress_policy: Literal["private_network_only", "allow_configured"]
    allowed_providers: list[str]
    configured_endpoints: dict[str, dict] = Field(default_factory=dict)
    updated_at: datetime | None = None


class UpdateEgressPolicyRequest(BaseModel):
    data_egress_policy: Literal["private_network_only", "allow_configured"]
    allowed_providers: list[str] = Field(default_factory=lambda: ["local_deterministic", "openai_compatible"])
    provider_api_keys: dict[str, str] = Field(default_factory=dict)
    provider_base_urls: dict[str, str] = Field(default_factory=dict)
