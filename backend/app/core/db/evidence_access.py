"""Shared transactional evidence authorization helpers (ADR-002, ADR-006, ADR-010).

Lives in ``app.core.db`` so independent domain modules (audits, reports, capa,
documents, approvals, jobs) can share identical active-evidence and source-version
predicates without violating Import Linter vertical independence contracts.

Lock order when ``lock=True``:
    audit_projects -> documents (ORDER BY id) -> document_versions (ORDER BY id)
    -> project_document_versions (ORDER BY document_version_id)
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

TENANT_WIDE_ROLES = frozenset({"tenant_admin", "audit_manager"})


def frozen_manifest_document_version_ids(document: dict) -> set[UUID]:
    """Read the version references from a frozen manifest document entry."""
    try:
        version_ids = {
            UUID(str(document[key]))
            for key in ("version_id", "document_version_id")
            if key in document
        }
        if version_ids:
            return version_ids
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Invalid frozen manifest version reference") from exc
    raise HTTPException(status_code=500, detail="Missing frozen manifest version reference")


async def assert_project_membership(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    lock: bool = False,
    not_found_detail: str = "Audit project not found",
    forbidden_detail: str = "No project access permission",
) -> None:
    """Verify non-deleted project existence and caller membership (optionally FOR SHARE)."""
    lock_sql = " FOR SHARE" if lock else ""
    proj = await session.scalar(
        text(
            f"""
            SELECT id FROM audit_projects
            WHERE tenant_id = :tid AND id = :pid AND deleted_at IS NULL{lock_sql}
            """
        ),
        {"tid": tenant_id, "pid": project_id},
    )
    if proj is None:
        raise HTTPException(status_code=404, detail=not_found_detail)
    if actor_role in TENANT_WIDE_ROLES:
        return
    member = await session.scalar(
        text(
            f"""
            SELECT 1 FROM project_memberships
            WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid{lock_sql}
            """
        ),
        {"tid": tenant_id, "pid": project_id, "uid": actor_user_id},
    )
    if not member:
        raise HTTPException(status_code=403, detail=forbidden_detail)


async def fetch_project_active_version_ids(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    project_id: UUID,
    version_ids: Iterable[UUID],
    lock: bool = False,
) -> set[UUID]:
    """Return subset of ``version_ids`` currently active, ready, and non-deleted in ``project_id``.

    Predicate:
        audit_projects.deleted_at IS NULL
        AND project_document_versions.status = 'active'
        AND document_versions.upload_status = 'ready'
        AND documents.deleted_at IS NULL
    """
    unique_vids = sorted(set(version_ids), key=str)
    if not unique_vids:
        return set()

    if lock:
        proj_ok = await session.scalar(
            text(
                """
                SELECT id FROM audit_projects
                WHERE tenant_id = :tid AND id = :pid AND deleted_at IS NULL
                FOR SHARE
                """
            ),
            {"tid": tenant_id, "pid": project_id},
        )
        if proj_ok is None:
            return set()

        # Lock parent documents -> document_versions -> project_document_versions in ascending ID order.
        await session.execute(
            text(
                """
                SELECT d.id
                FROM documents d
                WHERE d.tenant_id = :tid
                  AND d.id IN (
                      SELECT dv.document_id
                      FROM document_versions dv
                      WHERE dv.tenant_id = :tid
                        AND dv.id = ANY(CAST(:vids AS uuid[]))
                  )
                ORDER BY d.id ASC
                FOR SHARE
                """
            ),
            {"tid": tenant_id, "vids": unique_vids},
        )
        await session.execute(
            text(
                """
                SELECT dv.id
                FROM document_versions dv
                WHERE dv.tenant_id = :tid
                  AND dv.id = ANY(CAST(:vids AS uuid[]))
                ORDER BY dv.id ASC
                FOR SHARE
                """
            ),
            {"tid": tenant_id, "vids": unique_vids},
        )
        rows = (
            await session.execute(
                text(
                    """
                    SELECT pdv.document_version_id
                    FROM project_document_versions pdv
                    JOIN document_versions dv
                      ON dv.tenant_id = pdv.tenant_id AND dv.id = pdv.document_version_id
                    JOIN documents d
                      ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    WHERE pdv.tenant_id = :tid
                      AND pdv.project_id = :pid
                      AND pdv.document_version_id = ANY(CAST(:vids AS uuid[]))
                      AND pdv.status = 'active'
                      AND dv.upload_status = 'ready'
                      AND d.deleted_at IS NULL
                    ORDER BY pdv.document_version_id ASC
                    FOR SHARE OF pdv
                    """
                ),
                {"tid": tenant_id, "pid": project_id, "vids": unique_vids},
            )
        ).scalars().all()
        return set(rows)

    rows = (
        await session.execute(
            text(
                """
                SELECT pdv.document_version_id
                FROM project_document_versions pdv
                JOIN audit_projects p
                  ON p.tenant_id = pdv.tenant_id AND p.id = pdv.project_id
                JOIN document_versions dv
                  ON dv.tenant_id = pdv.tenant_id AND dv.id = pdv.document_version_id
                JOIN documents d
                  ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                WHERE pdv.tenant_id = :tid
                  AND pdv.project_id = :pid
                  AND pdv.document_version_id = ANY(CAST(:vids AS uuid[]))
                  AND p.deleted_at IS NULL
                  AND pdv.status = 'active'
                  AND dv.upload_status = 'ready'
                  AND d.deleted_at IS NULL
                """
            ),
            {"tid": tenant_id, "pid": project_id, "vids": unique_vids},
        )
    ).scalars().all()
    return set(rows)


async def assert_project_evidence_versions_active(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    project_id: UUID,
    version_ids: Iterable[UUID],
    lock: bool = True,
    status_code: int = 403,
    detail: str = (
        "One or more evidence versions have been revoked or are unavailable in this project "
        "(EVIDENCE_ACCESS_REVOKED)"
    ),
) -> set[UUID]:
    """Assert that every UUID in ``version_ids`` is currently active and ready in ``project_id``."""
    unique_vids = set(version_ids)
    if not unique_vids:
        return set()
    active = await fetch_project_active_version_ids(
        session,
        tenant_id=tenant_id,
        project_id=project_id,
        version_ids=unique_vids,
        lock=lock,
    )
    if len(active) != len(unique_vids):
        raise HTTPException(status_code=status_code, detail=detail)
    return active


async def assert_source_version_authorized(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    version_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    lock: bool = False,
    require_ready: bool = True,
) -> dict:
    """Verify caller has authorization to read/share a source document version.

    Allowed callers:
    - tenant_admin / audit_manager
    - the version's uploader (``dv.uploaded_by == actor_user_id``)
    - an active member of ANY non-deleted project with an active link to this version
    """
    lock_sql = " FOR SHARE OF d, dv" if lock else ""
    ready_clause = "AND dv.upload_status = 'ready'" if require_ready else ""
    row = (
        await session.execute(
            text(
                f"""
                SELECT dv.id, dv.document_id, dv.uploaded_by, dv.upload_status
                FROM document_versions dv
                JOIN documents d
                  ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                WHERE dv.tenant_id = :tid
                  AND dv.id = :vid
                  {ready_clause}
                  AND d.deleted_at IS NULL{lock_sql}
                """
            ),
            {"tid": tenant_id, "vid": version_id},
        )
    ).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Ready document version not found")

    if actor_role in TENANT_WIDE_ROLES or row["uploaded_by"] == actor_user_id:
        return dict(row)

    pdv_lock = " FOR SHARE OF pdv" if lock else ""
    authorized = await session.scalar(
        text(
            f"""
            SELECT 1
            FROM project_document_versions pdv
            JOIN audit_projects p
              ON p.tenant_id = pdv.tenant_id AND p.id = pdv.project_id
            JOIN project_memberships pm
              ON pm.tenant_id = pdv.tenant_id AND pm.project_id = pdv.project_id
            WHERE pdv.tenant_id = :tid
              AND pdv.document_version_id = :vid
              AND pdv.status = 'active'
              AND p.deleted_at IS NULL
              AND pm.user_id = :uid
            LIMIT 1{pdv_lock}
            """
        ),
        {"tid": tenant_id, "vid": version_id, "uid": actor_user_id},
    )
    if not authorized:
        raise HTTPException(
            status_code=403,
            detail="No authorization to access or share this source document version",
        )
    return dict(row)
