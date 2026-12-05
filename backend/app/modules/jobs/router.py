"""Job inspection, cooperative cancellation, and subscribe-before-snapshot SSE routes (ADR-008)."""

from __future__ import annotations

import contextlib
import time
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.core.db.evidence_access import (
    assert_project_membership,
    assert_source_version_authorized,
)
from app.core.db.tenant import tenant_transaction
from app.core.queue.leases import request_job_cancel
from app.core.queue.sse import publish_job_notification, stream_job_events
from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles

router = APIRouter(prefix="/api/v1", tags=["jobs"])

_TENANT_WIDE_ROLES = frozenset({"tenant_admin", "audit_manager"})
_REQUIRE_CANCEL = Depends(require_roles("tenant_admin", "audit_manager", "auditor"))


class JobStatusResponse(BaseModel):
    job_id: UUID
    job_type: str
    resource_pool: str
    resource_id: UUID | None = None
    status: str
    progress_pct: int
    stage: str
    version: int
    cancel_requested: bool
    error_code: str | None = None
    error_detail: str | None = None
    created_at: datetime
    updated_at: datetime


class CancelJobResponse(BaseModel):
    job_id: UUID
    status: str
    cancel_requested: bool
    version: int
    already_terminal: bool


async def _authorize_job(
    session,
    *,
    tenant_id: UUID,
    job_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> dict:
    row = (
        await session.execute(
            text(
                """
                SELECT id, job_type, resource_pool, resource_id, status,
                       progress_pct, stage, version, cancel_requested,
                       error_code, error_detail, created_at, updated_at
                FROM background_jobs
                WHERE tenant_id = :tid AND id = :jid
                """
            ),
            {"tid": tenant_id, "jid": job_id},
        )
    ).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Background job not found")

    if actor_role not in _TENANT_WIDE_ROLES:
        jtype = str(row["job_type"] or "")
        rid = row["resource_id"]
        if jtype == "document_parse" and rid is not None:
            try:
                await assert_source_version_authorized(
                    session,
                    tenant_id=tenant_id,
                    version_id=rid,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    lock=False,
                    require_ready=False,
                )
            except HTTPException as exc:
                raise HTTPException(
                    status_code=403, detail="No authorization to access this job"
                ) from exc
        elif jtype in ("audit_run", "audit_run_resume") and rid is not None:
            proj_id = await session.scalar(
                text("SELECT project_id FROM audit_runs WHERE tenant_id = :tid AND id = :rid"),
                {"tid": tenant_id, "rid": rid},
            )
            if proj_id is None:
                raise HTTPException(status_code=403, detail="No authorization to access this job")
            await assert_project_membership(
                session,
                tenant_id=tenant_id,
                project_id=proj_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                lock=False,
                forbidden_detail="No authorization to access this job",
            )
        else:
            raise HTTPException(status_code=403, detail="No authorization to access this job")
    return dict(row)


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(
    job_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory = getattr(request.app.state, "app_session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Job service unavailable")

    async with tenant_transaction(factory, principal.tenant_id) as session:
        row = await _authorize_job(
            session,
            tenant_id=principal.tenant_id,
            job_id=job_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )
        return JobStatusResponse(
            job_id=row["id"],
            job_type=str(row["job_type"]),
            resource_pool=str(row["resource_pool"]),
            resource_id=row["resource_id"],
            status=str(row["status"]),
            progress_pct=int(row["progress_pct"] or 0),
            stage=str(row["stage"] or ""),
            version=int(row["version"]),
            cancel_requested=bool(row["cancel_requested"]),
            error_code=row["error_code"],
            error_detail=row["error_detail"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@router.post("/jobs/{job_id}/cancel", response_model=CancelJobResponse)
async def post_cancel_job(
    job_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_CANCEL],
):
    factory = getattr(request.app.state, "app_session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Job service unavailable")

    async with tenant_transaction(factory, principal.tenant_id) as session:
        await _authorize_job(
            session,
            tenant_id=principal.tenant_id,
            job_id=job_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )
        res = await request_job_cancel(session, tenant_id=principal.tenant_id, job_id=job_id)
        if res is None:
            raise HTTPException(status_code=404, detail="Background job not found")

    settings = getattr(request.app.state, "settings", None)
    if settings and settings.redis_url:
        with contextlib.suppress(Exception):
            await publish_job_notification(
                settings.redis_url,
                tenant_id=principal.tenant_id,
                job_id=job_id,
                payload={
                    "schema_version": "1.0",
                    "job_id": str(job_id),
                    "status": res["status"],
                    "cancel_requested": res["cancel_requested"],
                    "version": res["version"],
                },
            )

    return CancelJobResponse(**res)


@router.get("/stream/jobs/{job_id}")
async def get_stream_job(
    job_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory = getattr(request.app.state, "app_session_factory", None)
    settings = getattr(request.app.state, "settings", None)
    if factory is None or settings is None:
        raise HTTPException(status_code=503, detail="Stream service unavailable")

    async with tenant_transaction(factory, principal.tenant_id) as session:
        await _authorize_job(
            session,
            tenant_id=principal.tenant_id,
            job_id=job_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )

    async def _reauthorize() -> bool:
        try:
            if principal.token_exp and time.time() >= principal.token_exp:
                return False
            live_role = principal.role
            auth_factory = getattr(request.app.state, "auth_session_factory", None)
            if auth_factory is not None:
                async with auth_factory() as auth_sess:
                    live = (
                        await auth_sess.execute(
                            text(
                                """
                                SELECT m.role, m.status AS m_status, m.authz_version,
                                       u.status AS u_status, t.status AS t_status,
                                       CASE WHEN CAST(:fid AS uuid) IS NULL THEN true
                                            ELSE EXISTS (
                                                SELECT 1 FROM auth_refresh_tokens rt
                                                WHERE rt.family_id = CAST(:fid AS uuid)
                                                  AND rt.tenant_id = :tid
                                                  AND rt.user_id = :uid
                                                  AND rt.revoked_at IS NULL
                                                  AND rt.consumed_at IS NULL
                                                  AND rt.expires_at > now()
                                            )
                                       END AS session_active
                                FROM auth_memberships m
                                JOIN auth_users u ON u.id = m.user_id
                                JOIN auth_tenants_directory t ON t.id = m.tenant_id
                                WHERE m.tenant_id = :tid AND m.user_id = :uid
                                """
                            ),
                            {
                                "tid": principal.tenant_id,
                                "uid": principal.user_id,
                                "fid": principal.session_family_id,
                            },
                        )
                    ).mappings().one_or_none()
                    if (
                        live is None
                        or live["m_status"] != "active"
                        or live["u_status"] != "active"
                        or live["t_status"] != "active"
                        or not live["session_active"]
                        or int(live["authz_version"]) != principal.authz_version
                    ):
                        return False
                    live_role = str(live["role"])
            async with tenant_transaction(factory, principal.tenant_id) as session:
                await _authorize_job(
                    session,
                    tenant_id=principal.tenant_id,
                    job_id=job_id,
                    actor_user_id=principal.user_id,
                    actor_role=live_role,
                )
            return True
        except Exception:  # noqa: BLE001
            return False

    return StreamingResponse(
        stream_job_events(
            factory,
            redis_url=settings.redis_url,
            tenant_id=principal.tenant_id,
            job_id=job_id,
            reauthorize_fn=_reauthorize,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
