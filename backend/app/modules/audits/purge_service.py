"""Physical deletion of controlled pilot batches, with storage cleanup after commit."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.modules.audits.schemas import ProjectPurgeResponse


async def purge_project(
    factory,
    storage,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    expected_authz_version: int,
    session_family_id: UUID,
    request_id: str | None = None,
) -> ProjectPurgeResponse:
    try:
        async with tenant_transaction(factory, tenant_id) as session:
            await assert_live_authz_in_tx(
                session,
                tenant_id=tenant_id,
                user_id=actor_user_id,
                expected_authz_version=expected_authz_version,
                session_family_id=session_family_id,
                allowed_roles=["tenant_admin"],
            )
            result = await session.scalar(
                text("SELECT public.sp_purge_project(:tid, :pid, :uid, :ver, :fid)"),
                {
                    "tid": tenant_id,
                    "pid": project_id,
                    "uid": actor_user_id,
                    "ver": expected_authz_version,
                    "fid": session_family_id,
                },
            )
            storage_keys = result.pop("storage_keys")
            await session.execute(
                text("""
                    INSERT INTO audit_events (
                        occurred_at, id, tenant_id, actor_type, actor_id, action,
                        target_type, target_id, request_id, payload_json
                    ) VALUES (now(), :id, :tid, 'user', :uid, 'project.purged',
                              'audit_project', :pid, :req, CAST(:payload AS jsonb))
                """),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "uid": actor_user_id,
                    "pid": project_id,
                    "req": request_id,
                    "payload": json.dumps(result),
                },
            )
    except DBAPIError as exc:
        message = str(exc.orig or exc)
        for marker, code, detail in (
            ("SP_PURGE_NOT_FOUND", 404, "Project not found"),
            ("SP_PURGE_LEGAL_HOLD", 409, "An exclusively linked document is under legal hold"),
            ("SP_PURGE_BUSY", 409, "Project resources have active jobs; retry after completion"),
            ("SP_PURGE_REFERENCED", 409, "Document evidence is retained by another audit or CAPA"),
        ):
            if marker in message:
                raise HTTPException(status_code=code, detail=detail) from exc
        raise

    deleted_objects = 0
    failed_keys = []
    for key in storage_keys:
        try:
            await asyncio.to_thread(storage.delete, key)
            deleted_objects += 1
        except Exception:  # noqa: BLE001 - best-effort storage cleanup after DB commit
            failed_keys.append(key)
    return ProjectPurgeResponse(
        **result,
        deleted_storage_objects=deleted_objects,
        failed_storage_keys=failed_keys,
    )
