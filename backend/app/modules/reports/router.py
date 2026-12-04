"""HTTP routes for audit report listing, export, and tamper-verified download (M4.1)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles
from app.modules.reports.schemas import ExportReportRequest, ReportItemResponse
from app.modules.reports.service import download_report, export_run_report, list_run_reports

router = APIRouter(prefix="/api/v1", tags=["reports"])

_REQUIRE_EXPORTER = Depends(require_roles("tenant_admin", "audit_manager", "reviewer", "auditor"))


def _app_deps(request: Request):
    app_f = getattr(request.app.state, "app_session_factory", None)
    storage = getattr(request.app.state, "storage", None)
    if app_f is None or storage is None:
        raise HTTPException(status_code=503, detail="Report service unavailable")
    return app_f, storage


@router.get("/runs/{run_id}/reports", response_model=list[ReportItemResponse])
async def get_run_reports_route(
    run_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    app_f, _ = _app_deps(request)
    if principal.is_api_key and "reports:meta:read" not in principal.api_key_scopes:
        raise HTTPException(
            status_code=403,
            detail="API key lacks 'reports:meta:read' scope",
        )
    return await list_run_reports(
        app_f,
        tenant_id=principal.tenant_id,
        run_id=run_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        api_key_project_id=principal.api_key_project_id if principal.is_api_key else None,
    )


@router.post("/runs/{run_id}/reports/exports", response_model=ReportItemResponse, status_code=201)
async def post_export_run_report_route(
    run_id: UUID,
    payload: ExportReportRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_EXPORTER],
):
    app_f, storage = _app_deps(request)
    is_api_key = bool(principal.is_api_key or getattr(request.state, "is_api_key", False))
    return await export_run_report(
        app_f,
        storage,
        tenant_id=principal.tenant_id,
        run_id=run_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        is_api_key=is_api_key,
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
        fmt=payload.format,
        report_revision=payload.report_revision,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/reports/{report_id}/download")
async def get_download_report_route(
    report_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    app_f, storage = _app_deps(request)
    is_api_key = bool(principal.is_api_key or getattr(request.state, "is_api_key", False))
    result = await download_report(
        app_f,
        storage,
        tenant_id=principal.tenant_id,
        report_id=report_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        is_api_key=is_api_key,
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
        request_id=getattr(request.state, "request_id", None),
    )
    return Response(
        content=result.content,
        media_type=result.mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{result.filename}"',
            "X-Content-Type-Options": "nosniff",
            "X-Report-SHA256": result.sha256_hex,
            "Cache-Control": "no-store",
        },
    )
