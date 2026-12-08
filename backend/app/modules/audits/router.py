"""Audit templates & projects REST router."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.modules.audits.purge_service import purge_project
from app.modules.audits.schemas import (
    AuditProjectCreateRequest,
    AuditProjectDetail,
    AuditProjectItem,
    AuditTemplateCreateRequest,
    AuditTemplateItem,
    MemberCandidateItem,
    ProjectMemberResponse,
    ProjectMemberUpsertRequest,
    ProjectPurgeResponse,
    QuickSetupProjectRequest,
)
from app.modules.audits.service import (
    attach_document_version,
    bootstrap_preset_templates,
    create_project,
    create_template,
    get_project_detail,
    list_project_member_candidates,
    list_projects,
    list_reviewer_candidates,
    list_templates,
    quick_setup_project,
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


@router.delete("/api/v1/projects/{project_id}/purge", response_model=ProjectPurgeResponse)
async def purge_project_route(
    project_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(require_roles("tenant_admin"))],
):
    if principal.is_api_key or principal.session_family_id is None:
        raise HTTPException(status_code=403, detail="Purge requires a human tenant_admin session")
    storage = getattr(request.app.state, "storage", None)
    if storage is None:
        raise HTTPException(status_code=503, detail="Storage unavailable")
    return await purge_project(
        _factory(request), storage, tenant_id=principal.tenant_id, project_id=project_id,
        actor_user_id=principal.user_id, expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
        request_id=getattr(request.state, "request_id", None),
    )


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


@router.post("/api/v1/templates/bootstrap-presets", response_model=list[AuditTemplateItem])
async def post_bootstrap_presets_route(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
):
    return await bootstrap_preset_templates(
        _factory(request),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/api/v1/projects/quick-setup", response_model=AuditProjectDetail, status_code=201)
async def post_quick_setup_project_route(
    payload: QuickSetupProjectRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
):
    return await quick_setup_project(
        _factory(request),
        getattr(request.app.state, "auth_session_factory", None),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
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


@router.get("/api/v1/projects/reviewer-candidates", response_model=list[MemberCandidateItem])
async def get_reviewer_candidates_route(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_AUDITOR],
    q: str = "",
    limit: int = 20,
):
    return await list_reviewer_candidates(
        getattr(request.app.state, "auth_session_factory", None),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        q=q,
        limit=limit,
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


@router.get("/api/v1/projects/{project_id}/member-candidates", response_model=list[MemberCandidateItem])
async def get_project_member_candidates_route(
    project_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await list_project_member_candidates(
        _factory(request),
        getattr(request.app.state, "auth_session_factory", None),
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
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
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
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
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
