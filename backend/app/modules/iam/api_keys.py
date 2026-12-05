"""Scoped read-only service API keys (sp_live_*) running exclusively on sp_auth (ADR-010, M4.2)."""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.tenant import auth_transaction, tenant_transaction
from app.core.ids import new_uuid7
from app.core.security import generate_opaque_token, sha256_bytes

ALLOWED_API_KEY_SCOPES = frozenset({"runs:read", "reports:meta:read"})
ApiKeyScope = Literal["runs:read", "reports:meta:read"]


class CreateApiKeyRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    project_id: UUID
    scopes: list[ApiKeyScope] = Field(..., min_length=1, max_length=4)
    expires_in_days: int = Field(default=30, ge=1, le=365)


class ApiKeyItem(BaseModel):
    id: UUID
    name: str
    public_id: str
    project_id: UUID | None = None
    scopes: list[str]
    expires_at: datetime
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    created_at: datetime


class CreateApiKeyResponse(ApiKeyItem):
    plaintext_key: str


async def list_api_keys(auth_session_factory, *, tenant_id: UUID) -> list[ApiKeyItem]:
    async with auth_transaction(auth_session_factory) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, name, public_id, project_id, scopes,
                           expires_at, revoked_at, last_used_at, created_at
                    FROM auth_api_keys
                    WHERE tenant_id = :tid
                    ORDER BY created_at DESC
                    """
                ),
                {"tid": tenant_id},
            )
        ).mappings().all()
        return [ApiKeyItem(**dict(r)) for r in rows]


async def create_api_key(
    auth_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    payload: CreateApiKeyRequest,
    request_id: str | None,
    expected_authz_version: int | None = None,
    session_family_id: UUID | None = None,
    app_session_factory=None,
) -> CreateApiKeyResponse:
    unique_scopes = sorted(set(payload.scopes))
    if not unique_scopes or not set(unique_scopes).issubset(ALLOWED_API_KEY_SCOPES):
        raise HTTPException(status_code=400, detail="Unsupported API key scope requested")

    if app_session_factory is not None:
        async with tenant_transaction(app_session_factory, tenant_id) as app_sess:
            proj_ok = await app_sess.scalar(
                text(
                    """
                    SELECT id FROM audit_projects
                    WHERE tenant_id = :tid AND id = :pid AND deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "pid": payload.project_id},
            )
            if proj_ok is None:
                raise HTTPException(status_code=404, detail="Target audit project not found in tenant")

    sp_id = new_uuid7()
    key_id = new_uuid7()
    public_id = secrets.token_hex(8)
    raw_secret = generate_opaque_token(32)
    plaintext_key = f"sp_live_{public_id}.{raw_secret}"
    secret_hash = sha256_bytes(raw_secret)
    expires_at = datetime.now(UTC) + timedelta(days=payload.expires_in_days)

    async with tenant_transaction(auth_session_factory, tenant_id) as session:
        await assert_live_authz_in_tx(
            session,
            tenant_id=tenant_id,
            user_id=actor_user_id,
            expected_authz_version=expected_authz_version,
            session_family_id=session_family_id,
            allowed_roles=("tenant_admin",),
        )
        await session.execute(
            text(
                """
                INSERT INTO auth_service_principals (id, tenant_id, name, role, status, created_by)
                VALUES (:spid, :tid, :name, 'viewer', 'active', :creator)
                """
            ),
            {"spid": sp_id, "tid": tenant_id, "name": payload.name.strip(), "creator": actor_user_id},
        )
        row = (
            await session.execute(
                text(
                    """
                    INSERT INTO auth_api_keys (
                        id, tenant_id, service_principal_id, name, project_id,
                        public_id, secret_sha256, scopes, resource_scope_json,
                        expires_at, created_by
                    )
                    VALUES (
                        :kid, :tid, :spid, :name, :pid,
                        :pub, :shash, CAST(:scopes AS text[]), CAST(:rscope AS jsonb),
                        :exp, :creator
                    )
                    RETURNING id, name, public_id, project_id, scopes,
                              expires_at, revoked_at, last_used_at, created_at
                    """
                ),
                {
                    "kid": key_id,
                    "tid": tenant_id,
                    "spid": sp_id,
                    "name": payload.name.strip(),
                    "pid": payload.project_id,
                    "pub": public_id,
                    "shash": secret_hash,
                    "scopes": unique_scopes,
                    "rscope": json.dumps({"project_id": str(payload.project_id)}),
                    "exp": expires_at,
                    "creator": actor_user_id,
                },
            )
        ).mappings().one()

        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'iam.api_key_created', 'api_key', :kid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "kid": key_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "public_id": public_id,
                        "project_id": str(payload.project_id),
                        "scopes": unique_scopes,
                        "expires_at": expires_at.isoformat(),
                    }
                ),
            },
        )

        return CreateApiKeyResponse(**dict(row), plaintext_key=plaintext_key)


async def revoke_api_key(
    auth_session_factory,
    *,
    tenant_id: UUID,
    key_id: UUID,
    actor_user_id: UUID,
    request_id: str | None,
    expected_authz_version: int | None = None,
    session_family_id: UUID | None = None,
) -> ApiKeyItem:
    async with tenant_transaction(auth_session_factory, tenant_id) as session:
        await assert_live_authz_in_tx(
            session,
            tenant_id=tenant_id,
            user_id=actor_user_id,
            expected_authz_version=expected_authz_version,
            session_family_id=session_family_id,
            allowed_roles=("tenant_admin",),
        )
        row = (
            await session.execute(
                text(
                    """
                    UPDATE auth_api_keys
                    SET revoked_at = COALESCE(revoked_at, now())
                    WHERE tenant_id = :tid AND id = :kid
                    RETURNING id, name, public_id, project_id, scopes,
                              expires_at, revoked_at, last_used_at, created_at
                    """
                ),
                {"tid": tenant_id, "kid": key_id},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="API key not found")

        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'iam.api_key_revoked', 'api_key', :kid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "kid": key_id,
                "req_id": request_id,
                "payload": json.dumps({"public_id": row["public_id"]}),
            },
        )
        return ApiKeyItem(**dict(row))
