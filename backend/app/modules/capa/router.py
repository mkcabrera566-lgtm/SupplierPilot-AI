"""HTTP routes for CAPA creation, evidence submission, and independent review/closure (M4.1)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.modules.capa.schemas import (
    CapaActionItem,
    CapaDetailResponse,
    CreateCapaRequest,
    ReviewCapaRequest,
    SubmitCapaEvidenceRequest,
)
from app.modules.capa.service import (
    create_capa_action,
    get_capa_detail,
    list_project_capas,
    review_capa_submission,
    submit_capa_evidence,
)
from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles

router = APIRouter(prefix="/api/v1", tags=["capa"])

_REQUIRE_CREATOR = Depends(require_roles("tenant_admin", "audit_manager", "reviewer", "auditor"))
_REQUIRE_REVIEWER = Depends(require_roles("tenant_admin", "audit_manager", "reviewer"))


def _factories(request: Request):
    app_f = getattr(request.app.state, "app_session_factory", None)
    auth_f = getattr(request.app.state, "auth_session_factory", None)
    if app_f is None or auth_f is None:
        raise HTTPException(status_code=503, detail="CAPA service unavailable")
    return app_f, auth_f


@router.get("/projects/{project_id}/capa", response_model=list[CapaActionItem])
async def get_project_capas_route(
    project_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
    status: str | None = None,
):
    app_f, _ = _factories(request)
    return await list_project_capas(
        app_f,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        status_filter=status,
    )


@router.post("/projects/{project_id}/capa", response_model=CapaActionItem, status_code=201)
async def post_create_capa_route(
    project_id: UUID,
    payload: CreateCapaRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_CREATOR],
):
    app_f, auth_f = _factories(request)
    is_api_key = bool(principal.is_api_key or getattr(request.state, "is_api_key", False))
    return await create_capa_action(
        app_f,
        auth_f,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        is_api_key=is_api_key,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/capa/{capa_id}", response_model=CapaDetailResponse)
async def get_capa_detail_route(
    capa_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    app_f, _ = _factories(request)
    return await get_capa_detail(
        app_f,
        tenant_id=principal.tenant_id,
        capa_id=capa_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.post("/capa/{capa_id}/submissions", response_model=CapaDetailResponse, status_code=201)
async def post_submit_capa_evidence_route(
    capa_id: UUID,
    payload: SubmitCapaEvidenceRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    app_f, _ = _factories(request)
    is_api_key = bool(principal.is_api_key or getattr(request.state, "is_api_key", False))
    return await submit_capa_evidence(
        app_f,
        tenant_id=principal.tenant_id,
        capa_id=capa_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        is_api_key=is_api_key,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/capa/{capa_id}/review", response_model=CapaDetailResponse)
async def post_review_capa_route(
    capa_id: UUID,
    payload: ReviewCapaRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_REVIEWER],
):
    app_f, _ = _factories(request)
    is_api_key = bool(principal.is_api_key or getattr(request.state, "is_api_key", False))
    return await review_capa_submission(
        app_f,
        tenant_id=principal.tenant_id,
        capa_id=capa_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        is_api_key=is_api_key,
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )
