"""CAPA service enforcing tenant isolation, frozen evidence versions, and independent closure SoD (M4.1)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.evidence_access import (
    assert_project_evidence_versions_active,
    assert_project_membership,
    fetch_project_active_version_ids,
)
from app.core.db.tenant import auth_transaction, tenant_transaction
from app.core.ids import new_uuid7
from app.modules.capa.schemas import (
    CapaActionItem,
    CapaDetailResponse,
    CapaEvidenceItem,
    CapaSubmissionItem,
    CreateCapaRequest,
    ReviewCapaRequest,
    SubmitCapaEvidenceRequest,
)

_TENANT_WIDE_ROLES = frozenset({"tenant_admin", "audit_manager"})
_CREATOR_ROLES = frozenset({"tenant_admin", "audit_manager", "reviewer", "auditor"})
_REVIEWER_ROLES = ("tenant_admin", "audit_manager", "reviewer")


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
        raise HTTPException(status_code=403, detail="Project membership required for CAPA access")


def _compute_close_eligibility(
    *,
    actor_user_id: UUID,
    actor_role: str,
    status: str,
    assignee_user_id: UUID,
    latest_submitter_id: UUID | None,
) -> tuple[bool, str | None]:
    if status != "submitted":
        return False, None
    if actor_role not in _REVIEWER_ROLES:
        return False, "仅独立复核人或管理员可关闭整改项"
    if actor_user_id == assignee_user_id:
        return False, "职责分离（SoD）限制：整改责任人不可自审关闭"
    if latest_submitter_id is not None and actor_user_id == latest_submitter_id:
        return False, "职责分离（SoD）限制：佐证提交人不可自审关闭"
    return True, None


def _row_to_action(
    row: dict[str, Any],
    *,
    actor_user_id: UUID,
    actor_role: str,
    latest_submitter_id: UUID | None = None,
) -> CapaActionItem:
    can_close, block_reason = _compute_close_eligibility(
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        status=str(row["status"]),
        assignee_user_id=row["assignee_user_id"],
        latest_submitter_id=latest_submitter_id,
    )
    return CapaActionItem(
        id=row["id"],
        project_id=row["project_id"],
        run_id=row["run_id"],
        report_id=row["report_id"],
        finding_id=row["finding_id"],
        checklist_code=row.get("checklist_code"),
        checklist_title=row.get("checklist_title"),
        title=str(row["title"]),
        description=str(row["description"] or ""),
        severity=row["severity"],
        status=row["status"],
        assignee_user_id=row["assignee_user_id"],
        created_by=row["created_by"],
        due_date=row.get("due_date"),
        latest_submission_id=row.get("latest_submission_id"),
        closed_by=row.get("closed_by"),
        closed_at=row.get("closed_at"),
        closure_comment=row.get("closure_comment"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        can_current_user_close=can_close,
        sod_block_reason=block_reason,
    )


async def list_project_capas(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    status_filter: str | None = None,
) -> list[CapaActionItem]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        proj = await session.scalar(
            text("SELECT id FROM audit_projects WHERE tenant_id = :tid AND id = :pid"),
            {"tid": tenant_id, "pid": project_id},
        )
        if proj is None:
            raise HTTPException(status_code=404, detail="Audit project not found")
        await _assert_project_access(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

        rows = (
            await session.execute(
                text(
                    """
                    SELECT ca.*,
                           ci.item_code AS checklist_code,
                           ci.title AS checklist_title,
                           ls.submitted_by AS latest_submitter_id
                    FROM capa_actions ca
                    LEFT JOIN audit_findings f
                      ON f.tenant_id = ca.tenant_id AND f.id = ca.finding_id
                    LEFT JOIN project_checklist_items ci
                      ON ci.tenant_id = f.tenant_id AND ci.id = f.checklist_item_id
                    LEFT JOIN capa_submissions ls
                      ON ls.tenant_id = ca.tenant_id AND ls.id = ca.latest_submission_id
                    WHERE ca.tenant_id = :tid
                      AND ca.project_id = :pid
                      AND (CAST(:st AS text) IS NULL OR ca.status = CAST(:st AS text))
                    ORDER BY
                        CASE ca.status
                            WHEN 'submitted' THEN 0
                            WHEN 'open' THEN 1
                            WHEN 'rejected' THEN 2
                            ELSE 3
                        END,
                        ca.due_date ASC NULLS LAST,
                        ca.created_at DESC
                    """
                ),
                {"tid": tenant_id, "pid": project_id, "st": status_filter},
            )
        ).mappings().all()

        return [
            _row_to_action(
                dict(r),
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                latest_submitter_id=r.get("latest_submitter_id"),
            )
            for r in rows
        ]


async def get_capa_detail(
    app_session_factory,
    *,
    tenant_id: UUID,
    capa_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> CapaDetailResponse:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT ca.*,
                           ci.item_code AS checklist_code,
                           ci.title AS checklist_title,
                           ls.submitted_by AS latest_submitter_id
                    FROM capa_actions ca
                    LEFT JOIN audit_findings f
                      ON f.tenant_id = ca.tenant_id AND f.id = ca.finding_id
                    LEFT JOIN project_checklist_items ci
                      ON ci.tenant_id = f.tenant_id AND ci.id = f.checklist_item_id
                    LEFT JOIN capa_submissions ls
                      ON ls.tenant_id = ca.tenant_id AND ls.id = ca.latest_submission_id
                    WHERE ca.tenant_id = :tid AND ca.id = :cid
                    """
                ),
                {"tid": tenant_id, "cid": capa_id},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="CAPA action not found")

        await _assert_project_access(
            session,
            tenant_id=tenant_id,
            project_id=row["project_id"],
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

        sub_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, submission_number, submitted_by, summary,
                           review_status, reviewed_by, reviewed_at, review_comment, created_at
                    FROM capa_submissions
                    WHERE tenant_id = :tid AND capa_action_id = :cid
                    ORDER BY submission_number DESC
                    """
                ),
                {"tid": tenant_id, "cid": capa_id},
            )
        ).mappings().all()

        ev_rows = (
            await session.execute(
                text(
                    """
                    SELECT cse.submission_id, cse.document_version_id, cse.note, cse.created_at AS attached_at,
                           dv.document_id, dv.original_filename, dv.version_number,
                           d.title AS document_title
                    FROM capa_submission_evidence cse
                    JOIN document_versions dv
                      ON dv.tenant_id = cse.tenant_id AND dv.id = cse.document_version_id
                    JOIN documents d
                      ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    WHERE cse.tenant_id = :tid
                      AND cse.submission_id IN (
                          SELECT id FROM capa_submissions
                          WHERE tenant_id = :tid AND capa_action_id = :cid
                      )
                    ORDER BY cse.created_at ASC
                    """
                ),
                {"tid": tenant_id, "cid": capa_id},
            )
        ).mappings().all()

        active_vids = await fetch_project_active_version_ids(
            session,
            tenant_id=tenant_id,
            project_id=row["project_id"],
            version_ids=[er["document_version_id"] for er in ev_rows],
            lock=False,
        )

        ev_by_sub: dict[UUID, list[CapaEvidenceItem]] = {}
        latest_sub_has_revoked = False
        for er in ev_rows:
            is_auth = er["document_version_id"] in active_vids
            if not is_auth and er["submission_id"] == row.get("latest_submission_id"):
                latest_sub_has_revoked = True
            ev_by_sub.setdefault(er["submission_id"], []).append(
                CapaEvidenceItem(
                    document_version_id=er["document_version_id"] if is_auth else None,
                    document_id=er["document_id"] if is_auth else None,
                    document_title=str(er["document_title"]) if is_auth else "[已撤权或不可用证据]",
                    original_filename=str(er["original_filename"]) if is_auth else "[REDACTED]",
                    version_number=int(er["version_number"]),
                    note=str(er["note"] or "") if is_auth else "",
                    attached_at=er["attached_at"],
                    redacted=not is_auth,
                )
            )

        base_item = _row_to_action(
            dict(row),
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            latest_submitter_id=row.get("latest_submitter_id"),
        )
        if base_item.can_current_user_close and latest_sub_has_revoked:
            base_item = base_item.model_copy(
                update={
                    "can_current_user_close": False,
                    "sod_block_reason": "部分或全部整改佐证已从项目撤权，无法关闭，请退回重改",
                }
            )
        submissions = [
            CapaSubmissionItem(
                id=sr["id"],
                submission_number=int(sr["submission_number"]),
                submitted_by=sr["submitted_by"],
                summary=str(sr["summary"]),
                review_status=sr["review_status"],
                reviewed_by=sr.get("reviewed_by"),
                reviewed_at=sr.get("reviewed_at"),
                review_comment=sr.get("review_comment"),
                created_at=sr["created_at"],
                evidence=ev_by_sub.get(sr["id"], []),
            )
            for sr in sub_rows
        ]
        return CapaDetailResponse(**base_item.model_dump(), submissions=submissions)


async def create_capa_action(
    app_session_factory,
    auth_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    is_api_key: bool,
    payload: CreateCapaRequest,
    request_id: str | None,
) -> CapaActionItem:
    if is_api_key:
        raise HTTPException(status_code=403, detail="API keys cannot create CAPA actions")
    if actor_role not in _CREATOR_ROLES:
        raise HTTPException(status_code=403, detail="Insufficient role to create CAPA actions")

    # Verify assignee is an active member of the same tenant via sp_auth
    async with auth_transaction(auth_session_factory) as auth_sess:
        assignee_row = (
            await auth_sess.execute(
                text(
                    """
                    SELECT m.role
                    FROM auth_memberships m
                    JOIN auth_users u ON u.id = m.user_id
                    WHERE m.tenant_id = :tid
                      AND m.user_id = :uid
                      AND m.status = 'active'
                      AND u.status = 'active'
                    """
                ),
                {"tid": tenant_id, "uid": payload.assignee_user_id},
            )
        ).mappings().one_or_none()
        if assignee_row is None:
            raise HTTPException(status_code=400, detail="Assignee is not an active member of this tenant")
        assignee_role = str(assignee_row["role"])

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            lock=True,
            forbidden_detail="Project membership required for CAPA access",
        )
        if assignee_role not in _TENANT_WIDE_ROLES:
            assignee_member = await session.scalar(
                text(
                    """
                    SELECT 1 FROM project_memberships
                    WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid
                    FOR SHARE
                    """
                ),
                {"tid": tenant_id, "pid": project_id, "uid": payload.assignee_user_id},
            )
            if not assignee_member:
                raise HTTPException(
                    status_code=400,
                    detail="Assignee must be a member of this project (CAPA_ASSIGNEE_NOT_PROJECT_MEMBER)",
                )

        # Verify report, run, finding, and project all belong together within the same tenant
        check_row = (
            await session.execute(
                text(
                    """
                    SELECT r.id AS run_id,
                           ar.id AS report_id,
                           f.id AS finding_id,
                           ci.item_code AS checklist_code,
                           ci.title AS checklist_title
                    FROM audit_runs r
                    JOIN audit_reports ar
                      ON ar.tenant_id = r.tenant_id
                     AND ar.run_id = r.id
                     AND ar.id = :rep_id
                    JOIN audit_findings f
                      ON f.tenant_id = r.tenant_id
                     AND f.run_id = r.id
                     AND f.id = :fid
                    LEFT JOIN project_checklist_items ci
                      ON ci.tenant_id = f.tenant_id
                     AND ci.id = f.checklist_item_id
                    WHERE r.tenant_id = :tid
                      AND r.id = :rid
                      AND r.project_id = :pid
                    """
                ),
                {
                    "tid": tenant_id,
                    "pid": project_id,
                    "rid": payload.run_id,
                    "rep_id": payload.report_id,
                    "fid": payload.finding_id,
                },
            )
        ).mappings().one_or_none()
        if check_row is None:
            raise HTTPException(
                status_code=400,
                detail="Report, run, finding, and project must belong to the same approved audit run",
            )

        capa_id = new_uuid7()
        row = (
            await session.execute(
                text(
                    """
                    INSERT INTO capa_actions (
                        tenant_id, id, project_id, run_id, report_id, finding_id,
                        title, description, severity, status,
                        assignee_user_id, created_by, due_date
                    )
                    VALUES (
                        :tid, :cid, :pid, :rid, :rep_id, :fid,
                        :title, :desc, :sev, 'open',
                        :assignee, :creator, :due
                    )
                    RETURNING *
                    """
                ),
                {
                    "tid": tenant_id,
                    "cid": capa_id,
                    "pid": project_id,
                    "rid": payload.run_id,
                    "rep_id": payload.report_id,
                    "fid": payload.finding_id,
                    "title": payload.title.strip(),
                    "desc": payload.description.strip(),
                    "sev": payload.severity,
                    "assignee": payload.assignee_user_id,
                    "creator": actor_user_id,
                    "due": payload.due_date,
                },
            )
        ).mappings().one()

        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'capa.created', 'capa_action', :cid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "cid": capa_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "project_id": str(project_id),
                        "run_id": str(payload.run_id),
                        "report_id": str(payload.report_id),
                        "finding_id": str(payload.finding_id),
                        "assignee_user_id": str(payload.assignee_user_id),
                        "severity": payload.severity,
                    }
                ),
            },
        )

        merged = dict(row)
        merged["checklist_code"] = check_row["checklist_code"]
        merged["checklist_title"] = check_row["checklist_title"]
        return _row_to_action(merged, actor_user_id=actor_user_id, actor_role=actor_role)


async def submit_capa_evidence(
    app_session_factory,
    *,
    tenant_id: UUID,
    capa_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    is_api_key: bool,
    payload: SubmitCapaEvidenceRequest,
    request_id: str | None,
) -> CapaDetailResponse:
    if is_api_key:
        raise HTTPException(status_code=403, detail="API keys cannot submit CAPA remediation evidence")

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        capa = (
            await session.execute(
                text(
                    """
                    SELECT * FROM capa_actions
                    WHERE tenant_id = :tid AND id = :cid
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "cid": capa_id},
            )
        ).mappings().one_or_none()
        if capa is None:
            raise HTTPException(status_code=404, detail="CAPA action not found")

        await _assert_project_access(
            session,
            tenant_id=tenant_id,
            project_id=capa["project_id"],
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

        if actor_user_id != capa["assignee_user_id"] and actor_role not in _CREATOR_ROLES:
            raise HTTPException(
                status_code=403,
                detail="Only the assigned owner or an authorized auditor/admin can submit CAPA evidence",
            )
        if capa["status"] not in ("open", "rejected"):
            raise HTTPException(
                status_code=409,
                detail=f"CAPA action in status '{capa['status']}' cannot accept a new submission",
            )

        # Deduplicate & verify every attached evidence document_version is active, ready, and linked to project
        unique_vids = list(dict.fromkeys(payload.evidence_version_ids))
        if unique_vids:
            await assert_project_evidence_versions_active(
                session,
                tenant_id=tenant_id,
                project_id=capa["project_id"],
                version_ids=unique_vids,
                lock=True,
                status_code=400,
                detail="All CAPA evidence document versions must be active, ready, and linked to this project",
            )

        max_num = await session.scalar(
            text(
                """
                SELECT COALESCE(MAX(submission_number), 0)
                FROM capa_submissions
                WHERE tenant_id = :tid AND capa_action_id = :cid
                """
            ),
            {"tid": tenant_id, "cid": capa_id},
        )
        sub_id = new_uuid7()
        next_num = int(max_num or 0) + 1
        await session.execute(
            text(
                """
                INSERT INTO capa_submissions (
                    tenant_id, id, capa_action_id, submission_number,
                    submitted_by, summary, review_status
                )
                VALUES (
                    :tid, :sid, :cid, :snum,
                    :actor, :summary, 'pending'
                )
                """
            ),
            {
                "tid": tenant_id,
                "sid": sub_id,
                "cid": capa_id,
                "snum": next_num,
                "actor": actor_user_id,
                "summary": payload.summary.strip(),
            },
        )

        for vid in unique_vids:
            note = str(payload.evidence_notes.get(str(vid), "")).strip()[:500]
            await session.execute(
                text(
                    """
                    INSERT INTO capa_submission_evidence (
                        tenant_id, submission_id, document_version_id, note
                    )
                    VALUES (:tid, :sid, :vid, :note)
                    """
                ),
                {"tid": tenant_id, "sid": sub_id, "vid": vid, "note": note},
            )

        await session.execute(
            text(
                """
                UPDATE capa_actions
                SET status = 'submitted',
                    latest_submission_id = :sid,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND id = :cid
                """
            ),
            {"tid": tenant_id, "cid": capa_id, "sid": sub_id},
        )

        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'capa.submitted', 'capa_action', :cid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "cid": capa_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "submission_id": str(sub_id),
                        "submission_number": next_num,
                        "evidence_version_ids": [str(v) for v in unique_vids],
                    }
                ),
            },
        )

    return await get_capa_detail(
        app_session_factory,
        tenant_id=tenant_id,
        capa_id=capa_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )


async def review_capa_submission(
    app_session_factory,
    *,
    tenant_id: UUID,
    capa_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    is_api_key: bool,
    expected_authz_version: int | None,
    session_family_id: UUID | None,
    payload: ReviewCapaRequest,
    request_id: str | None,
) -> CapaDetailResponse:
    """Independently close or return a submitted CAPA under transactional authz lock & strict SoD."""
    if is_api_key:
        raise HTTPException(
            status_code=403,
            detail="API keys are strictly forbidden on CAPA closure/review endpoints (CAPA_API_KEY_FORBIDDEN)",
        )

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        # Serialize against concurrent IAM revocation FIRST (fixed lock order!)
        live_role, _ = await assert_live_authz_in_tx(
            session,
            tenant_id=tenant_id,
            user_id=actor_user_id,
            expected_authz_version=expected_authz_version,
            session_family_id=session_family_id,
            allowed_roles=_REVIEWER_ROLES,
        )

        capa = (
            await session.execute(
                text(
                    """
                    SELECT * FROM capa_actions
                    WHERE tenant_id = :tid AND id = :cid
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "cid": capa_id},
            )
        ).mappings().one_or_none()
        if capa is None:
            raise HTTPException(status_code=404, detail="CAPA action not found")

        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=capa["project_id"],
            actor_user_id=actor_user_id,
            actor_role=live_role,
            lock=True,
            forbidden_detail="Project membership required for CAPA access",
        )

        if capa["status"] != "submitted" or capa["latest_submission_id"] is None:
            raise HTTPException(
                status_code=409,
                detail=f"CAPA action in status '{capa['status']}' is not awaiting review",
            )
        if (
            payload.expected_submission_id is not None
            and payload.expected_submission_id != capa["latest_submission_id"]
        ):
            raise HTTPException(
                status_code=409,
                detail="CAPA has a newer submission than expected; please refresh before reviewing",
            )

        sub = (
            await session.execute(
                text(
                    """
                    SELECT * FROM capa_submissions
                    WHERE tenant_id = :tid AND id = :sid AND capa_action_id = :cid
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "sid": capa["latest_submission_id"], "cid": capa_id},
            )
        ).mappings().one_or_none()
        if sub is None or sub["review_status"] != "pending":
            raise HTTPException(status_code=409, detail="Latest CAPA submission has already been reviewed")

        # Strict CAPA SoD: neither assignee nor evidence submitter may review/close!
        if actor_user_id == capa["assignee_user_id"] or actor_user_id == sub["submitted_by"]:
            raise HTTPException(
                status_code=403,
                detail="CAPA assignee or evidence submitter cannot independently close/review this CAPA (CAPA_SOD_VIOLATION)",
            )

        if payload.decision == "approve":
            ev_vids = list(
                (
                    await session.execute(
                        text(
                            """
                            SELECT document_version_id
                            FROM capa_submission_evidence
                            WHERE tenant_id = :tid AND submission_id = :sid
                            """
                        ),
                        {"tid": tenant_id, "sid": sub["id"]},
                    )
                ).scalars().all()
            )
            if len(ev_vids) < 1:
                raise HTTPException(
                    status_code=400,
                    detail="At least one frozen remediation evidence document version is required to close a CAPA",
                )
            await assert_project_evidence_versions_active(
                session,
                tenant_id=tenant_id,
                project_id=capa["project_id"],
                version_ids=ev_vids,
                lock=True,
                status_code=409,
                detail="One or more CAPA remediation evidence versions have been revoked or deleted (EVIDENCE_ACCESS_REVOKED)",
            )

        new_sub_status = "approved" if payload.decision == "approve" else "rejected"
        new_capa_status = "closed" if payload.decision == "approve" else "rejected"

        await session.execute(
            text(
                """
                UPDATE capa_submissions
                SET review_status = :rst,
                    reviewed_by = :actor,
                    reviewed_at = clock_timestamp(),
                    review_comment = :comment
                WHERE tenant_id = :tid AND id = :sid AND review_status = 'pending'
                """
            ),
            {
                "rst": new_sub_status,
                "actor": actor_user_id,
                "comment": payload.comment.strip(),
                "tid": tenant_id,
                "sid": sub["id"],
            },
        )

        if payload.decision == "approve":
            upd = await session.execute(
                text(
                    """
                    UPDATE capa_actions
                    SET status = 'closed',
                        closed_by = :actor,
                        closed_at = clock_timestamp(),
                        closure_comment = :comment,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :cid AND status = 'submitted'
                    """
                ),
                {
                    "actor": actor_user_id,
                    "comment": payload.comment.strip(),
                    "tid": tenant_id,
                    "cid": capa_id,
                },
            )
        else:
            upd = await session.execute(
                text(
                    """
                    UPDATE capa_actions
                    SET status = 'rejected',
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :cid AND status = 'submitted'
                    """
                ),
                {"tid": tenant_id, "cid": capa_id},
            )
        if upd.rowcount != 1:
            raise HTTPException(status_code=409, detail="Concurrent CAPA review conflict")

        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    :action, 'capa_action', :cid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "action": "capa.closed" if new_capa_status == "closed" else "capa.rejected",
                "cid": capa_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "submission_id": str(sub["id"]),
                        "decision": payload.decision,
                        "comment": payload.comment.strip(),
                    }
                ),
            },
        )

    return await get_capa_detail(
        app_session_factory,
        tenant_id=tenant_id,
        capa_id=capa_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
