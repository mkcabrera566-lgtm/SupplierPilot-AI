"""HITL approval queue, package detail, SoD exception grants & decision routes (ADR-007, ADR-010)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request

from app.modules.approvals.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalDetailResponse,
    ApprovalQueueItem,
    GrantSodExceptionRequest,
    SodExceptionGrantResponse,
)
from app.modules.approvals.service import (
    get_approval_detail,
    grant_sod_exception,
    list_approvals,
    submit_approval_decision,
)
from app.modules.iam.dependencies import CurrentPrincipal, require_roles

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])

_REQUIRE_APPROVER = Depends(require_roles("reviewer", "audit_manager", "tenant_admin"))
_REQUIRE_EXCEPTION_GRANTER = Depends(require_roles("audit_manager", "tenant_admin"))


def _factories(request: Request):
    app_f = getattr(request.app.state, "app_session_factory", None)
    auth_f = getattr(request.app.state, "auth_session_factory", None)
    if app_f is None or auth_f is None:
        raise HTTPException(status_code=503, detail="Approval service unavailable")
    return app_f, auth_f


@router.get("", response_model=list[ApprovalQueueItem])
async def get_approvals_route(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_APPROVER],
    status: str | None = None,
):
    app_f, _ = _factories(request)
    return await list_approvals(
        app_f,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        status_filter=status,
    )


@router.get("/{approval_id}", response_model=ApprovalDetailResponse)
async def get_approval_detail_route(
    approval_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_APPROVER],
):
    app_f, _ = _factories(request)
    return await get_approval_detail(
        app_f,
        tenant_id=principal.tenant_id,
        approval_id=approval_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.post("/{approval_id}/sod-exceptions", response_model=SodExceptionGrantResponse, status_code=201)
async def post_grant_sod_exception_route(
    approval_id: UUID,
    payload: GrantSodExceptionRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_EXCEPTION_GRANTER],
):
    app_f, auth_f = _factories(request)
    return await grant_sod_exception(
        app_f,
        auth_f,
        tenant_id=principal.tenant_id,
        approval_id=approval_id,
        granter_user_id=principal.user_id,
        granter_role=principal.role,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
    )


@router.post("/{approval_id}/decision", response_model=ApprovalDecisionResponse)
async def post_approval_decision_route(
    approval_id: UUID,
    payload: ApprovalDecisionRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_APPROVER],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    app_f, auth_f = _factories(request)
    is_api_key = bool(principal.is_api_key or getattr(request.state, "is_api_key", False))
    return await submit_approval_decision(
        app_f,
        auth_f,
        tenant_id=principal.tenant_id,
        approval_id=approval_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        is_api_key=is_api_key,
        payload=payload,
        idempotency_key=idempotency_key,
        request_id=getattr(request.state, "request_id", None),
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
    )
