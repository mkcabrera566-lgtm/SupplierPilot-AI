"""Audit runs, findings override, visual review, missing-evidence attestation & durable SSE router (ADR-006/007/011)."""

from __future__ import annotations

import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import text

from app.core.db.tenant import tenant_transaction
from app.modules.audits.run_schemas import (
    AuditRunDetailResponse,
    AuditRunSummary,
    FindingOverrideRequest,
    MissingEvidenceAttestationRequest,
    MissingEvidenceAttestationResponse,
    RunFindingItem,
    StartAuditRunRequest,
    VisualReviewConfirmRequest,
)
from app.modules.audits.run_service import (
    _assert_run_access,
    cancel_audit_run,
    confirm_visual_review,
    get_run_detail,
    list_project_runs,
    list_run_findings,
    override_finding,
    start_audit_run,
    stream_durable_run_events,
    submit_missing_evidence_attestation,
)
from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles

router = APIRouter(tags=["audit_runs"])

_REQUIRE_AUDITOR = Depends(require_roles("tenant_admin", "audit_manager", "auditor"))
_REQUIRE_REVIEWER_OR_AUDITOR = Depends(require_roles("tenant_admin", "audit_manager", "auditor", "reviewer"))


def _factory(request: Request):
    f = getattr(request.app.state, "app_session_factory", None)
    if f is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return f


@router.post("/api/v1/projects/{project_id}/runs", response_model=AuditRunSummary, status_code=201)
async def post_start_run(
    project_id: UUID,
    payload: StartAuditRunRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    return await start_audit_run(
        _factory(request),
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        payload=payload,
        idempotency_key=idempotency_key,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/api/v1/projects/{project_id}/runs", response_model=list[AuditRunSummary])
async def get_project_runs_route(
    project_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    effective_role = principal.role
    if principal.is_api_key:
        if "runs:read" not in principal.api_key_scopes or principal.api_key_project_id != project_id:
            raise HTTPException(
                status_code=403,
                detail="API key lacks 'runs:read' scope or is not bound to this project",
            )
        # Project binding verified above; allow scoped read-only listing
        effective_role = "audit_manager"
    return await list_project_runs(
        _factory(request),
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        actor_role=effective_role,
    )


@router.get("/api/v1/runs/{run_id}", response_model=AuditRunDetailResponse)
async def get_run_route(
    run_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await get_run_detail(
        _factory(request),
        tenant_id=principal.tenant_id,
        run_id=run_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.get("/api/v1/runs/{run_id}/findings", response_model=list[RunFindingItem])
async def get_run_findings_route(
    run_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await list_run_findings(
        _factory(request),
        tenant_id=principal.tenant_id,
        run_id=run_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.patch("/api/v1/runs/{run_id}/findings/{finding_id}")
async def patch_finding_override_route(
    run_id: UUID,
    finding_id: UUID,
    payload: FindingOverrideRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
):
    return await override_finding(
        _factory(request),
        tenant_id=principal.tenant_id,
        run_id=run_id,
        finding_id=finding_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/api/v1/runs/{run_id}/findings/{finding_id}/confirm-visual-review")
async def post_confirm_visual_review_route(
    run_id: UUID,
    finding_id: UUID,
    payload: VisualReviewConfirmRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_REVIEWER_OR_AUDITOR],
):
    return await confirm_visual_review(
        _factory(request),
        tenant_id=principal.tenant_id,
        run_id=run_id,
        finding_id=finding_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post(
    "/api/v1/runs/{run_id}/missing-evidence-attestations",
    response_model=MissingEvidenceAttestationResponse,
    status_code=201,
)
async def post_missing_evidence_attestation_route(
    run_id: UUID,
    payload: MissingEvidenceAttestationRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
):
    return await submit_missing_evidence_attestation(
        _factory(request),
        tenant_id=principal.tenant_id,
        run_id=run_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/api/v1/runs/{run_id}/cancel")
async def post_cancel_run_route(
    run_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
):
    return await cancel_audit_run(
        _factory(request),
        tenant_id=principal.tenant_id,
        run_id=run_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.get("/api/v1/stream/runs/{run_id}")
async def get_stream_run_route(
    run_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
):
    factory = _factory(request)
    auth_f = getattr(request.app.state, "auth_session_factory", None)
    settings = getattr(request.app.state, "settings", None)
    if settings is None or auth_f is None:
        raise HTTPException(status_code=503, detail="Stream or authorization service unavailable")

    now_ts = time.time()
    if principal.token_exp and now_ts >= principal.token_exp:
        raise HTTPException(status_code=401, detail="Access token expired")

    async with tenant_transaction(factory, principal.tenant_id) as session:
        await _assert_run_access(
            session,
            tenant_id=principal.tenant_id,
            run_id=run_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )

    # Finding #20: Full fail-closed SSE reauthorization (session family, tenant, user, live role, authz_version, JWT exp)
    async def _reauthorize() -> bool:
        try:
            if principal.token_exp and time.time() >= principal.token_exp:
                return False
            async with auth_f() as auth_sess:
                live = (
                    await auth_sess.execute(
                        text(
                            """
                            SELECT m.role, m.status AS m_status, m.authz_version,
                                   u.status AS u_status, t.status AS t_status,
                                   CASE WHEN CAST(:fid AS uuid) IS NULL THEN false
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
                await _assert_run_access(
                    session,
                    tenant_id=principal.tenant_id,
                    run_id=run_id,
                    actor_user_id=principal.user_id,
                    actor_role=live_role,
                )
            return True
        except Exception:  # noqa: BLE001
            return False

    remaining_jwt_secs = (principal.token_exp - time.time()) if principal.token_exp else 840.0
    capped_duration = min(840.0, max(1.0, remaining_jwt_secs))

    return StreamingResponse(
        stream_durable_run_events(
            factory,
            redis_url=settings.redis_url,
            tenant_id=principal.tenant_id,
            run_id=run_id,
            last_event_id=last_event_id,
            reauthorize_fn=_reauthorize,
            max_duration_seconds=capped_duration,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
