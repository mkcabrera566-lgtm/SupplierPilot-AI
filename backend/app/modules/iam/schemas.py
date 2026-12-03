from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

TenantRole = Literal["tenant_admin", "audit_manager", "auditor", "reviewer", "viewer"]
MemberStatus = Literal["active", "revoked"]


class CsrfBootstrapResponse(BaseModel):
    csrf_token: str


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=256)
    tenant_slug: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if "@" not in normalized or normalized.startswith("@") or normalized.endswith("@"):
            raise ValueError("Invalid email address")
        local, _, domain = normalized.partition("@")
        if not local or "." not in domain:
            raise ValueError("Invalid email address")
        return normalized


class TenantSummary(BaseModel):
    id: UUID
    slug: str
    name: str
    role: TenantRole


class PrincipalResponse(BaseModel):
    user_id: UUID
    tenant_id: UUID
    tenant_slug: str
    tenant_name: str
    email: str
    display_name: str
    role: TenantRole
    authz_version: int


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int
    csrf_token: str
    principal: PrincipalResponse


class MemberItem(BaseModel):
    user_id: UUID
    email: str
    display_name: str
    role: TenantRole
    status: MemberStatus
    authz_version: int


class MemberUpdateRequest(BaseModel):
    role: TenantRole | None = None
    status: MemberStatus | None = None
