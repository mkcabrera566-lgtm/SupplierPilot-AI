from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class SupplierCreateRequest(BaseModel):
    code: str | None = Field(default=None, max_length=64)
    legal_name: str = Field(min_length=1, max_length=255)
    tax_or_credit_id: str | None = Field(default=None, max_length=128)
    category: str | None = Field(default=None, max_length=128)
    tier: str | None = Field(default=None, max_length=64)
    org_unit: str | None = Field(default=None, max_length=128)
    risk_level: str | None = Field(default=None, max_length=32)
    metadata_json: dict[str, Any] | None = None


class SupplierUpdateRequest(BaseModel):
    code: str | None = Field(default=None, max_length=64)
    legal_name: str | None = Field(default=None, min_length=1, max_length=255)
    tax_or_credit_id: str | None = Field(default=None, max_length=128)
    category: str | None = Field(default=None, max_length=128)
    tier: str | None = Field(default=None, max_length=64)
    org_unit: str | None = Field(default=None, max_length=128)
    risk_level: str | None = Field(default=None, max_length=32)
    metadata_json: dict[str, Any] | None = None


class SupplierItem(BaseModel):
    id: UUID
    code: str | None
    legal_name: str
    tax_or_credit_id: str | None
    category: str | None
    tier: str | None
    org_unit: str | None
    risk_level: str | None
    metadata_json: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime
