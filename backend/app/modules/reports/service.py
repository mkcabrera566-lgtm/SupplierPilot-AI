"""Authorized versioned report listing, idempotent PDF/XLSX export & tamper-checked downloads (M4.1)."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.evidence_access import (
    assert_project_membership,
    fetch_project_active_version_ids,
    frozen_manifest_document_version_ids,
)
from app.core.db.tenant import tenant_transaction
from app.core.errors import ProblemHTTPException
from app.core.ids import new_uuid7
from app.modules.reports.renderers import render_audit_report_pdf, render_audit_report_xlsx
from app.modules.reports.schemas import ReportItemResponse

_TENANT_WIDE_ROLES = frozenset({"tenant_admin", "audit_manager"})
_READ_ROLES = ("tenant_admin", "audit_manager", "reviewer", "auditor", "viewer")
_EXPORT_ROLES = ("tenant_admin", "audit_manager", "reviewer", "auditor")


@dataclass(frozen=True)
class DownloadedReport:
    content: bytes
    mime_type: str
    filename: str
    sha256_hex: str


def _row_to_item(row: dict[str, Any]) -> ReportItemResponse:
    signed_raw = row.get("signed_digest_sha256")
    return ReportItemResponse(
        id=row["id"],
        run_id=row["run_id"],
        report_revision=int(row["report_revision"]),
        approval_decision_id=row["approval_decision_id"],
        format=row["format"],
        content_sha256_hex=bytes(row["content_sha256"]).hex(),
        signed_digest_sha256_hex=bytes(signed_raw).hex() if signed_raw else None,
        renderer_version=str(row.get("renderer_version") or "sp-report-v1"),
        byte_size=int(row.get("byte_size") or 0),
        mime_type=str(row.get("mime_type") or "application/json"),
        filename=str(row.get("filename") or f"audit_report_rev{row['report_revision']}.{row['format']}"),
        created_by=row.get("created_by"),
        created_at=row["created_at"],
    )


async def _assert_project_access(
    session,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> None:
    if actor_role in _TENANT_WIDE_ROLES:
        return
    is_member = await session.scalar(
        text(
            """
            SELECT 1 FROM project_memberships
            WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid
            """
        ),
        {"tid": tenant_id, "pid": project_id, "uid": actor_user_id},
    )
    if not is_member:
        raise HTTPException(status_code=403, detail="Project membership required for report access")


def _extract_cited_document_version_ids(report_doc: dict[str, Any]) -> set[UUID]:
    version_ids: set[UUID] = set()
    for finding in report_doc.get("findings") or []:
        for cit in finding.get("citations") or []:
            raw = cit.get("document_version_id")
            if raw is not None and str(raw).strip() != "":
                try:
                    version_ids.add(UUID(str(raw)))
                except ValueError as exc:
                    raise HTTPException(
                        status_code=500,
                        detail="Malformed evidence citation reference in signed report",
                    ) from exc
    return version_ids


async def _assert_evidence_still_authorized(
    session,
    *,
    tenant_id: UUID,
    project_id: UUID,
    run_id: UUID,
    report_doc: dict[str, Any],
) -> None:
    manifest = await session.scalar(
        text(
            """
            SELECT frozen_manifest_json FROM audit_runs
            WHERE tenant_id = :tid AND project_id = :pid AND id = :rid
            """
        ),
        {"tid": tenant_id, "pid": project_id, "rid": run_id},
    )
    required_ids = _extract_cited_document_version_ids(report_doc)
    for document in (manifest or {}).get("documents") or []:
        required_ids.update(frozen_manifest_document_version_ids(document))
    active_ids = await fetch_project_active_version_ids(
        session,
        tenant_id=tenant_id,
        project_id=project_id,
        version_ids=required_ids,
        lock=True,
    )
    if active_ids != required_ids:
        raise ProblemHTTPException(
            status_code=409,
            detail="One or more evidence versions used by this signed report are no longer available to the project",
            code="EVIDENCE_ACCESS_REVOKED",
        )


def _read_and_verify_bytes(storage, *, storage_key: str, expected_sha: bytes) -> bytes:
    try:
        total_size = storage.stat(storage_key)
        if total_size <= 0:
            data = b""
        else:
            data = b"".join(storage.open_range_stream(storage_key, start=0, end=total_size - 1))
    except (FileNotFoundError, RuntimeError) as exc:
        raise HTTPException(status_code=404, detail="Published report object not found in storage") from exc
    actual_sha = hashlib.sha256(data).digest()
    if actual_sha != expected_sha:
        raise HTTPException(
            status_code=500,
            detail="Published report integrity check failed (content SHA-256 mismatch)",
        )
    return data


async def list_run_reports(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    api_key_project_id: UUID | None = None,
) -> list[ReportItemResponse]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        run_row = (
            await session.execute(
                text("SELECT id, project_id FROM audit_runs WHERE tenant_id = :tid AND id = :rid"),
                {"tid": tenant_id, "rid": run_id},
            )
        ).mappings().one_or_none()
        if run_row is None:
            raise HTTPException(status_code=404, detail="Audit run not found")
        if api_key_project_id is not None:
            if run_row["project_id"] != api_key_project_id:
                raise HTTPException(
                    status_code=403,
                    detail="API key is not authorized for this run's project",
                )
        else:
            await _assert_project_access(
                session,
                tenant_id=tenant_id,
                project_id=run_row["project_id"],
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, run_id, report_revision, approval_decision_id, format,
                           content_sha256, signed_digest_sha256, renderer_version,
                           byte_size, mime_type, filename, created_by, created_at
                    FROM audit_reports
                    WHERE tenant_id = :tid AND run_id = :rid
                    ORDER BY report_revision DESC,
                             CASE format WHEN 'json' THEN 0 WHEN 'pdf' THEN 1 ELSE 2 END
                    """
                ),
                {"tid": tenant_id, "rid": run_id},
            )
        ).mappings().all()
        return [_row_to_item(dict(r)) for r in rows]


async def export_run_report(
    app_session_factory,
    storage,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    is_api_key: bool,
    expected_authz_version: int | None,
    session_family_id: UUID | None,
    fmt: str,
    report_revision: int | None,
    request_id: str | None,
) -> ReportItemResponse:
    """Idempotently render and persist PDF or XLSX from an immutable approved JSON report."""
    if is_api_key:
        raise HTTPException(
            status_code=403,
            detail="API keys cannot generate or export full audit report artifacts",
        )
    if fmt not in ("pdf", "xlsx"):
        raise HTTPException(status_code=400, detail="Export format must be 'pdf' or 'xlsx'")

    # Phase 1: Validate authz, project membership, evidence access, and locate/load source JSON
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        live_role, _ = await assert_live_authz_in_tx(
            session,
            tenant_id=tenant_id,
            user_id=actor_user_id,
            expected_authz_version=expected_authz_version,
            session_family_id=session_family_id,
            allowed_roles=_EXPORT_ROLES,
        )
        run_meta = (
            await session.execute(
                text(
                    """
                    SELECT r.id, r.project_id, p.title AS project_title, s.legal_name AS supplier_name
                    FROM audit_runs r
                    JOIN audit_projects p ON p.tenant_id = r.tenant_id AND p.id = r.project_id
                    JOIN suppliers s ON s.tenant_id = p.tenant_id AND s.id = p.supplier_id
                    WHERE r.tenant_id = :tid AND r.id = :rid
                    """
                ),
                {"tid": tenant_id, "rid": run_id},
            )
        ).mappings().one_or_none()
        if run_meta is None:
            raise HTTPException(status_code=404, detail="Audit run not found")
        project_id = run_meta["project_id"]
        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=live_role,
            lock=True,
            forbidden_detail="Project membership required for report access",
        )

        src_row = (
            await session.execute(
                text(
                    """
                    SELECT id, run_id, report_revision, approval_decision_id, storage_key,
                           content_sha256, signed_digest_sha256
                    FROM audit_reports
                    WHERE tenant_id = :tid
                      AND run_id = :rid
                      AND format = 'json'
                      AND (CAST(:rrev AS integer) IS NULL OR report_revision = CAST(:rrev AS integer))
                    ORDER BY report_revision DESC
                    LIMIT 1
                    """
                ),
                {"tid": tenant_id, "rid": run_id, "rrev": report_revision},
            )
        ).mappings().one_or_none()
        if src_row is None:
            raise HTTPException(
                status_code=404,
                detail="No approved source report found for this audit run",
            )

        target_rev = int(src_row["report_revision"])
        src_bytes = _read_and_verify_bytes(
            storage,
            storage_key=str(src_row["storage_key"]),
            expected_sha=bytes(src_row["content_sha256"]),
        )
        report_doc = json.loads(src_bytes.decode("utf-8"))
        await _assert_evidence_still_authorized(
            session,
            tenant_id=tenant_id,
            project_id=run_meta["project_id"],
            run_id=run_id,
            report_doc=report_doc,
        )

        # Fast idempotent check if already rendered
        existing = (
            await session.execute(
                text(
                    """
                    SELECT id, run_id, report_revision, approval_decision_id, format,
                           content_sha256, signed_digest_sha256, renderer_version,
                           byte_size, mime_type, filename, created_by, created_at
                    FROM audit_reports
                    WHERE tenant_id = :tid
                      AND run_id = :rid
                      AND report_revision = :rrev
                      AND format = :fmt
                    """
                ),
                {"tid": tenant_id, "rid": run_id, "rrev": target_rev, "fmt": fmt},
            )
        ).mappings().one_or_none()
        if existing is not None:
            return _row_to_item(dict(existing))

        project_title = str(run_meta["project_title"])
        supplier_name = str(run_meta["supplier_name"])
        source_report_id = src_row["id"]
        approval_decision_id = src_row["approval_decision_id"]
        signed_digest_bytes = (
            bytes(src_row["signed_digest_sha256"])
            if src_row.get("signed_digest_sha256")
            else bytes.fromhex(str(report_doc.get("signed_content_digest_sha256") or ""))
            if report_doc.get("signed_content_digest_sha256")
            else None
        )

    # Phase 2: CPU-bound deterministic rendering outside DB transaction
    if fmt == "pdf":
        rendered_bytes, renderer_ver = render_audit_report_pdf(
            report_doc,
            project_title=project_title,
            supplier_name=supplier_name,
        )
        mime_type = "application/pdf"
        filename = f"supplierpilot_audit_rev{target_rev}.pdf"
    else:
        rendered_bytes, renderer_ver = render_audit_report_xlsx(
            report_doc,
            project_title=project_title,
            supplier_name=supplier_name,
        )
        mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"supplierpilot_audit_rev{target_rev}.xlsx"

    content_sha = hashlib.sha256(rendered_bytes).digest()
    content_sha_hex = content_sha.hex()
    storage_key = f"tenants/{tenant_id}/reports/{run_id}/rev{target_rev}/audit_report-{content_sha_hex[:16]}.{fmt}"
    storage.put_stream_exclusive(
        storage_key,
        io.BytesIO(rendered_bytes),
        max_bytes=50 * 1024 * 1024,
    )

    # Phase 3: Atomic idempotent publish under transactional live authz + active evidence guard
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        live_role_p3, _ = await assert_live_authz_in_tx(
            session,
            tenant_id=tenant_id,
            user_id=actor_user_id,
            expected_authz_version=expected_authz_version,
            session_family_id=session_family_id,
            allowed_roles=_EXPORT_ROLES,
        )
        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=live_role_p3,
            lock=True,
            forbidden_detail="Project membership required for report access",
        )
        await _assert_evidence_still_authorized(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            run_id=run_id,
            report_doc=report_doc,
        )
        new_id = new_uuid7()
        inserted = (
            await session.execute(
                text(
                    """
                    INSERT INTO audit_reports (
                        tenant_id, id, run_id, report_revision, approval_decision_id,
                        format, storage_key, content_sha256,
                        source_report_id, signed_digest_sha256, renderer_version,
                        byte_size, mime_type, filename, created_by
                    )
                    VALUES (
                        :tid, :id, :rid, :rrev, :did,
                        :fmt, :skey, :sha,
                        :src_id, :signed_sha, :rver,
                        :bsize, :mime, :fname, :actor
                    )
                    ON CONFLICT (tenant_id, run_id, report_revision, format) DO NOTHING
                    RETURNING id
                    """
                ),
                {
                    "tid": tenant_id,
                    "id": new_id,
                    "rid": run_id,
                    "rrev": target_rev,
                    "did": approval_decision_id,
                    "fmt": fmt,
                    "skey": storage_key,
                    "sha": content_sha,
                    "src_id": source_report_id,
                    "signed_sha": signed_digest_bytes,
                    "rver": renderer_ver,
                    "bsize": len(rendered_bytes),
                    "mime": mime_type,
                    "fname": filename,
                    "actor": actor_user_id,
                },
            )
        ).scalar_one_or_none()

        published = (
            await session.execute(
                text(
                    """
                    SELECT id, run_id, report_revision, approval_decision_id, format,
                           content_sha256, signed_digest_sha256, renderer_version,
                           byte_size, mime_type, filename, created_by, created_at
                    FROM audit_reports
                    WHERE tenant_id = :tid
                      AND run_id = :rid
                      AND report_revision = :rrev
                      AND format = :fmt
                    """
                ),
                {"tid": tenant_id, "rid": run_id, "rrev": target_rev, "fmt": fmt},
            )
        ).mappings().one()

        if inserted is not None:
            await session.execute(
                text(
                    """
                    INSERT INTO audit_events (
                        occurred_at, id, tenant_id, actor_type, actor_id,
                        action, target_type, target_id, request_id, payload_json
                    )
                    VALUES (
                        now(), :id, :tid, 'user', :actor,
                        'report.exported', 'audit_report', :rep_id, :req_id, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "actor": actor_user_id,
                    "rep_id": published["id"],
                    "req_id": request_id,
                    "payload": json.dumps(
                        {
                            "run_id": str(run_id),
                            "report_revision": target_rev,
                            "format": fmt,
                            "content_sha256": content_sha_hex,
                            "renderer_version": renderer_ver,
                            "byte_size": len(rendered_bytes),
                        }
                    ),
                },
            )

        return _row_to_item(dict(published))


async def download_report(
    app_session_factory,
    storage,
    *,
    tenant_id: UUID,
    report_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    is_api_key: bool,
    expected_authz_version: int | None,
    session_family_id: UUID | None,
    request_id: str | None,
) -> DownloadedReport:
    if is_api_key:
        raise HTTPException(
            status_code=403,
            detail="API keys cannot download full report bodies",
        )

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        live_role, _ = await assert_live_authz_in_tx(
            session,
            tenant_id=tenant_id,
            user_id=actor_user_id,
            expected_authz_version=expected_authz_version,
            session_family_id=session_family_id,
            allowed_roles=_READ_ROLES,
        )
        rep = (
            await session.execute(
                text(
                    """
                    SELECT ar.id, ar.run_id, ar.report_revision, ar.format, ar.storage_key,
                           ar.content_sha256, ar.mime_type, ar.filename, ar.source_report_id,
                           r.project_id
                    FROM audit_reports ar
                    JOIN audit_runs r ON r.tenant_id = ar.tenant_id AND r.id = ar.run_id
                    WHERE ar.tenant_id = :tid AND ar.id = :rep_id
                    """
                ),
                {"tid": tenant_id, "rep_id": report_id},
            )
        ).mappings().one_or_none()
        if rep is None:
            raise HTTPException(status_code=404, detail="Published report not found")

        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=rep["project_id"],
            actor_user_id=actor_user_id,
            actor_role=live_role,
            lock=True,
            forbidden_detail="Project membership required for report access",
        )

        # Load the signed source JSON to check its citations alongside the frozen manifest.
        if rep["format"] == "json":
            src_storage_key = str(rep["storage_key"])
            src_expected_sha = bytes(rep["content_sha256"])
        else:
            src_row = (
                await session.execute(
                    text(
                        """
                        SELECT storage_key, content_sha256
                        FROM audit_reports
                        WHERE tenant_id = :tid
                          AND run_id = :rid
                          AND report_revision = :rrev
                          AND format = 'json'
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "rid": rep["run_id"],
                        "rrev": int(rep["report_revision"]),
                    },
                )
            ).mappings().one_or_none()
            if src_row is None:
                raise HTTPException(status_code=500, detail="Source JSON report missing")
            src_storage_key = str(src_row["storage_key"])
            src_expected_sha = bytes(src_row["content_sha256"])

        src_bytes = _read_and_verify_bytes(
            storage,
            storage_key=src_storage_key,
            expected_sha=src_expected_sha,
        )
        report_doc = json.loads(src_bytes.decode("utf-8"))
        await _assert_evidence_still_authorized(
            session,
            tenant_id=tenant_id,
            project_id=rep["project_id"],
            run_id=rep["run_id"],
            report_doc=report_doc,
        )

        if rep["format"] == "json":
            payload_bytes = src_bytes
        else:
            payload_bytes = _read_and_verify_bytes(
                storage,
                storage_key=str(rep["storage_key"]),
                expected_sha=bytes(rep["content_sha256"]),
            )

        sha_hex = bytes(rep["content_sha256"]).hex()
        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'report.downloaded', 'audit_report', :rep_id, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "rep_id": report_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "run_id": str(rep["run_id"]),
                        "report_revision": int(rep["report_revision"]),
                        "format": rep["format"],
                        "content_sha256": sha_hex,
                    }
                ),
            },
        )

        return DownloadedReport(
            content=payload_bytes,
            mime_type=str(rep["mime_type"] or "application/octet-stream"),
            filename=str(rep["filename"] or f"audit_report_rev{rep['report_revision']}.{rep['format']}"),
            sha256_hex=sha_hex,
        )
