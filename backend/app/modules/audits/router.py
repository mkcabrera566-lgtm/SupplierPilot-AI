"""Audit templates & projects REST router."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.modules.audits.schemas import (
    AuditProjectCreateRequest,
    AuditProjectDetail,
    AuditProjectItem,
    AuditTemplateCreateRequest,
    AuditTemplateItem,
    ProjectMemberResponse,
    ProjectMemberUpsertRequest,
)
from app.modules.audits.service import (
    attach_document_version,
    create_project,
    create_template,
    get_project_detail,
    list_projects,
    list_templates,
    revoke_document_version,
    upsert_project_member,
)
from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles

router = APIRouter(tags=["audits"])

_REQUIRE_MANAGER = Depends(require_roles("tenant_admin", "audit_manager"))
_REQUIRE_AUDITOR = Depends(require_roles("tenant_admin", "audit_manager", "auditor"))


def _factory(request: Request):
    factory = getattr(request.app.state, "app_session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return factory


@router.get("/api/v1/templates", response_model=list[AuditTemplateItem])
async def get_templates_route(
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await list_templates(_factory(request), tenant_id=principal.tenant_id)


@router.post("/api/v1/templates", response_model=AuditTemplateItem, status_code=201)
async def create_template_route(
    payload: AuditTemplateCreateRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_MANAGER],
):
    return await create_template(
        _factory(request),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/api/v1/projects", response_model=list[AuditProjectItem])
async def get_projects_route(
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await list_projects(
        _factory(request),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.post("/api/v1/projects", response_model=AuditProjectDetail, status_code=201)
async def create_project_route(
    payload: AuditProjectCreateRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_MANAGER],
):
    return await create_project(
        _factory(request),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/api/v1/projects/{project_id}", response_model=AuditProjectDetail)
async def get_project_route(
    project_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await get_project_detail(
        _factory(request),
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.post("/api/v1/projects/{project_id}/documents/{document_version_id}", status_code=204)
async def attach_doc_route(
    project_id: UUID,
    document_version_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
):
    await attach_document_version(
        _factory(request),
        tenant_id=principal.tenant_id,
        project_id=project_id,
        document_version_id=document_version_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        request_id=getattr(request.state, "request_id", None),
    )
    return Response(status_code=204)


@router.delete("/api/v1/projects/{project_id}/documents/{document_version_id}", status_code=204)
async def revoke_doc_route(
    project_id: UUID,
    document_version_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
):
    await revoke_document_version(
        _factory(request),
        tenant_id=principal.tenant_id,
        project_id=project_id,
        document_version_id=document_version_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        request_id=getattr(request.state, "request_id", None),
    )
    return Response(status_code=204)


@router.put("/api/v1/projects/{project_id}/members", response_model=ProjectMemberResponse)
async def upsert_member_route(
    project_id: UUID,
    payload: ProjectMemberUpsertRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_MANAGER],
):
    return await upsert_project_member(
        _factory(request),
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )
