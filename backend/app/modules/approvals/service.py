"""HITL approval queue, frozen package loader, SoD exception grants & atomic decision + Outbox resume (ADR-007/010)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.approval_package import build_canonical_approval_package
from app.core.certificate_conflicts import warning_messages
from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.modules.approvals.schemas import (
    ApprovalCitationView,
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalDetailResponse,
    ApprovalFindingView,
    ApprovalQueueItem,
    GrantSodExceptionRequest,
    SodExceptionGrantResponse,
)
from app.modules.approvals.sod import (
    ALLOWED_APPROVER_ROLES,
    SOD_POLICY_VERSION,
    assert_sod_compliant,
)

_TENANT_WIDE_ROLES = frozenset({"tenant_admin", "audit_manager"})


async def _verify_live_authz(
    auth_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    expected_authz_version: int | None = None,
    session_family_id: UUID | None = None,
) -> str:
    """Fail-closed authoritative live membership, tenant, user, authz_version & session check via sp_auth."""
    if auth_session_factory is None:
        raise HTTPException(status_code=503, detail="Authorization store unavailable")
    async with auth_session_factory() as auth_sess:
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
                {"tid": tenant_id, "uid": actor_user_id, "fid": session_family_id},
            )
        ).mappings().one_or_none()
        if (
            live is None
            or live["m_status"] != "active"
            or live["u_status"] != "active"
            or live["t_status"] != "active"
            or not live["session_active"]
        ):
            raise HTTPException(status_code=403, detail="Account, tenant, session, or membership revoked")
        if expected_authz_version is not None and int(live["authz_version"]) != expected_authz_version:
            raise HTTPException(status_code=403, detail="Authorization version changed; re-authenticate")
        return str(live["role"])


async def list_approvals(
    app_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    status_filter: str | None = None,
) -> list[ApprovalQueueItem]:
    """List approval queue hiding `preparing` requests until LangGraph Checkpoint is confirmed (ADR-007)."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT ar.id AS approval_id, ar.run_id, r.project_id,
                           p.title AS project_title, s.legal_name AS supplier_name,
                           ar.gate_revision, ar.status, r.overall_score, r.risk_tier,
                           ar.content_digest_sha256, ar.initiator_user_id,
                           ar.substantive_editor_ids, ar.created_at
                    FROM approval_requests ar
                    JOIN audit_runs r ON r.tenant_id = ar.tenant_id AND r.id = ar.run_id
                    JOIN audit_projects p ON p.tenant_id = r.tenant_id AND p.id = r.project_id
                    JOIN suppliers s ON s.tenant_id = p.tenant_id AND s.id = p.supplier_id
                    WHERE ar.tenant_id = :tid
                      AND ar.status <> 'preparing'
                      AND (CAST(:st AS text) IS NULL OR ar.status = CAST(:st AS text))
                      AND (
                          :is_wide = true
                          OR EXISTS (
                              SELECT 1 FROM project_memberships pm
                              WHERE pm.tenant_id = ar.tenant_id
                                AND pm.project_id = r.project_id
                                AND pm.user_id = :uid
                          )
                      )
                    ORDER BY ar.created_at DESC
                    LIMIT 100
                    """
                ),
                {
                    "tid": tenant_id,
                    "st": status_filter,
                    "is_wide": actor_role in _TENANT_WIDE_ROLES,
                    "uid": actor_user_id,
                },
            )
        ).mappings().all()

        out: list[ApprovalQueueItem] = []
        for r in rows:
            editors = list(r["substantive_editor_ids"] or [])
            can_approve = True
            block_reason = None
            if r["initiator_user_id"] == actor_user_id:
                can_approve = False
                block_reason = "SoD: 审计发起人不可自审"
            elif actor_user_id in editors:
                can_approve = False
                block_reason = "SoD: 实质编辑人不可自审"

            out.append(
                ApprovalQueueItem(
                    approval_id=r["approval_id"],
                    run_id=r["run_id"],
                    project_id=r["project_id"],
                    project_title=str(r["project_title"]),
                    supplier_name=str(r["supplier_name"]),
                    gate_revision=int(r["gate_revision"]),
                    status=str(r["status"]),
                    overall_score=r["overall_score"],
                    risk_tier=r["risk_tier"],
                    content_digest_hex=bytes(r["content_digest_sha256"]).hex(),
                    initiator_user_id=r["initiator_user_id"],
                    substantive_editor_ids=editors,
                    can_current_user_approve=can_approve,
                    sod_block_reason=block_reason,
                    created_at=r["created_at"],
                )
            )
        return out


async def get_approval_detail(
    app_session_factory,
    *,
    tenant_id: UUID,
    approval_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> ApprovalDetailResponse:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT ar.id AS approval_id, ar.run_id, r.project_id,
                           p.title AS project_title, s.legal_name AS supplier_name,
                           ar.gate_revision, ar.status, r.overall_score, r.risk_tier,
                           ar.content_digest_sha256, ar.initiator_user_id,
                           ar.substantive_editor_ids, ar.summary_json,
                           ar.package_snapshot_json, ar.visual_confirmations_json,
                           r.consistency_warnings_json, ar.created_at
                    FROM approval_requests ar
                    JOIN audit_runs r ON r.tenant_id = ar.tenant_id AND r.id = ar.run_id
                    JOIN audit_projects p ON p.tenant_id = r.tenant_id AND p.id = r.project_id
                    JOIN suppliers s ON s.tenant_id = p.tenant_id AND s.id = p.supplier_id
                    WHERE ar.tenant_id = :tid AND ar.id = :aid AND ar.status <> 'preparing'
                    """
                ),
                {"tid": tenant_id, "aid": approval_id},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Approval request not found")

        if actor_role not in _TENANT_WIDE_ROLES:
            member = await session.scalar(
                text(
                    """
                    SELECT 1 FROM project_memberships
                    WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid
                    """
                ),
                {"tid": tenant_id, "pid": row["project_id"], "uid": actor_user_id},
            )
            if not member:
                raise HTTPException(status_code=403, detail="No authorization to view this approval")

        # Determine currently authorized document_version_ids to redact any revoked evidence excerpts (Finding #8)
        active_vids = set(
            (
                await session.execute(
                    text(
                        """
                        SELECT pdv.document_version_id
                        FROM project_document_versions pdv
                        JOIN document_versions dv ON dv.tenant_id = pdv.tenant_id AND dv.id = pdv.document_version_id
                        JOIN documents d ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                        WHERE pdv.tenant_id = :tid
                          AND pdv.project_id = :pid
                          AND pdv.status = 'active'
                          AND d.deleted_at IS NULL
                        """
                    ),
                    {"tid": tenant_id, "pid": row["project_id"]},
                )
            ).scalars().all()
        )

        pkg = dict(row["package_snapshot_json"] or {})
        findings_out: list[ApprovalFindingView] = []

        if pkg.get("findings"):
            # Render from immutable signed/frozen package snapshot while enforcing live document revocation redaction!
            for f in pkg["findings"]:
                cits: list[ApprovalCitationView] = []
                for c in f.get("citations") or []:
                    dvid = UUID(str(c["document_version_id"]))
                    is_auth = dvid in active_vids and not bool(c.get("redacted"))
                    cits.append(
                        ApprovalCitationView(
                            citation_id=UUID(str(c["citation_id"])),
                            document_id=UUID(str(c["document_id"])),
                            document_version_id=dvid,
                            original_filename=str(c["original_filename"]) if is_auth else "[REDACTED: document revoked]",
                            parse_id=UUID(str(c["parse_id"])),
                            chunk_id=UUID(str(c["chunk_id"])),
                            citation_kind=str(c["citation_kind"]),
                            server_excerpt=str(c["server_excerpt"]) if is_auth else "",
                            verification_status=str(c["verification_status"]),
                            anchor_json=dict(c.get("anchor_json") or {}) if is_auth else {"redacted": True},
                            verification_detail=dict(c.get("verification_detail") or {}),
                            redacted=not is_auth,
                        )
                    )
                findings_out.append(
                    ApprovalFindingView(
                        finding_id=UUID(str(f["finding_id"])),
                        checklist_item_id=UUID(str(f["checklist_item_id"])),
                        item_code=str(f["item_code"]),
                        item_title=str(f["item_title"]),
                        ai_verdict=str(f["ai_verdict"]),
                        final_verdict=str(f["final_verdict"]),
                        ai_severity=str(f["ai_severity"]),
                        final_severity=str(f["final_severity"]),
                        retrieval_status=f.get("retrieval_status"),
                        citation_verification_status=f.get("citation_verification_status"),
                        evidence_coverage_status=f.get("evidence_coverage_status"),
                        title=str(f["title"]),
                        summary=str(f["summary"]),
                        is_human_overridden=bool(f.get("is_human_overridden")),
                        override_notes=f.get("override_notes"),
                        attestation_id=UUID(str(f["attestation_id"])) if f.get("attestation_id") else None,
                        visual_review_confirmed_by=UUID(str(f["visual_review_confirmed_by"])) if f.get("visual_review_confirmed_by") else None,
                        visual_review_crop_ref=f.get("visual_review_crop_ref"),
                        citations=cits,
                    )
                )
        else:
            # Fallback for legacy rows created before package_snapshot_json existed
            f_rows = (
                await session.execute(
                    text(
                        """
                        SELECT af.id AS finding_id, af.checklist_item_id,
                               pci.item_code, pci.title AS item_title,
                               af.ai_verdict, af.final_verdict, af.ai_severity, af.final_severity,
                               ce.retrieval_status, ce.citation_verification_status, ce.evidence_coverage_status,
                               af.title, af.summary, af.is_human_overridden, af.override_notes,
                               af.attestation_id, af.visual_review_confirmed_by, af.visual_review_crop_ref
                        FROM audit_findings af
                        JOIN project_checklist_items pci
                          ON pci.tenant_id = af.tenant_id AND pci.id = af.checklist_item_id
                        JOIN checklist_evaluations ce
                          ON ce.tenant_id = af.tenant_id AND ce.id = af.evaluation_id
                        WHERE af.tenant_id = :tid AND af.run_id = :rid
                        ORDER BY pci.ordinal ASC, af.created_at ASC
                        """
                    ),
                    {"tid": tenant_id, "rid": row["run_id"]},
                )
            ).mappings().all()
            c_rows = (
                await session.execute(
                    text(
                        """
                        SELECT ec.id AS citation_id, ec.finding_id, dv.document_id,
                               ec.document_version_id, dv.original_filename,
                               ec.parse_id, ec.chunk_id, ec.citation_kind,
                               ec.server_excerpt, ec.verification_status,
                               ec.anchor_json, ec.verification_detail_json
                        FROM evidence_citations ec
                        JOIN audit_findings af ON af.tenant_id = ec.tenant_id AND af.id = ec.finding_id
                        JOIN document_versions dv ON dv.tenant_id = ec.tenant_id AND dv.id = ec.document_version_id
                        WHERE ec.tenant_id = :tid AND af.run_id = :rid
                        ORDER BY ec.created_at ASC
                        """
                    ),
                    {"tid": tenant_id, "rid": row["run_id"]},
                )
            ).mappings().all()
            cits_by_finding: dict[UUID, list[ApprovalCitationView]] = {}
            for cr in c_rows:
                is_auth = cr["document_version_id"] in active_vids
                cits_by_finding.setdefault(cr["finding_id"], []).append(
                    ApprovalCitationView(
                        citation_id=cr["citation_id"],
                        document_id=cr["document_id"],
                        document_version_id=cr["document_version_id"],
                        original_filename=str(cr["original_filename"]) if is_auth else "[REDACTED: document revoked]",
                        parse_id=cr["parse_id"],
                        chunk_id=cr["chunk_id"],
                        citation_kind=str(cr["citation_kind"]),
                        server_excerpt=str(cr["server_excerpt"]) if is_auth else "",
                        verification_status=str(cr["verification_status"]),
                        anchor_json=dict(cr["anchor_json"] or {}) if is_auth else {"redacted": True},
                        verification_detail=dict(cr["verification_detail_json"] or {}),
                        redacted=not is_auth,
                    )
                )
            findings_out = [
                ApprovalFindingView(
                    finding_id=fr["finding_id"],
                    checklist_item_id=fr["checklist_item_id"],
                    item_code=str(fr["item_code"]),
                    item_title=str(fr["item_title"]),
                    ai_verdict=str(fr["ai_verdict"]),
                    final_verdict=str(fr["final_verdict"]),
                    ai_severity=str(fr["ai_severity"]),
                    final_severity=str(fr["final_severity"]),
                    retrieval_status=fr["retrieval_status"],
                    citation_verification_status=fr["citation_verification_status"],
                    evidence_coverage_status=fr["evidence_coverage_status"],
                    title=str(fr["title"]),
                    summary=str(fr["summary"]),
                    is_human_overridden=bool(fr["is_human_overridden"]),
                    override_notes=fr["override_notes"],
                    attestation_id=fr["attestation_id"],
                    visual_review_confirmed_by=fr["visual_review_confirmed_by"],
                    visual_review_crop_ref=fr["visual_review_crop_ref"],
                    citations=cits_by_finding.get(fr["finding_id"], []),
                )
                for fr in f_rows
            ]

        dec_row = (
            await session.execute(
                text(
                    """
                    SELECT id, decision, decided_by, sod_policy_version, sod_exception_ref,
                           comment, consumed_at, decided_at
                    FROM approval_decisions
                    WHERE tenant_id = :tid AND approval_request_id = :aid
                    LIMIT 1
                    """
                ),
                {"tid": tenant_id, "aid": approval_id},
            )
        ).mappings().one_or_none()

        editors = list(row["substantive_editor_ids"] or [])
        can_approve = True
        block_reason = None
        if row["initiator_user_id"] == actor_user_id:
            can_approve = False
            block_reason = "SoD: 审计发起人不可自审"
        elif actor_user_id in editors:
            can_approve = False
            block_reason = "SoD: 实质编辑人不可自审"

        consistency_warnings = warning_messages(pkg.get("consistency_warnings") or row["consistency_warnings_json"] or [])
        visual_confirmations = list(pkg.get("visual_confirmations") or row["visual_confirmations_json"] or [])

        return ApprovalDetailResponse(
            approval_id=row["approval_id"],
            run_id=row["run_id"],
            project_id=row["project_id"],
            project_title=str(row["project_title"]),
            supplier_name=str(row["supplier_name"]),
            gate_revision=int(row["gate_revision"]),
            status=str(row["status"]),
            overall_score=row["overall_score"],
            risk_tier=row["risk_tier"],
            content_digest_hex=bytes(row["content_digest_sha256"]).hex(),
            initiator_user_id=row["initiator_user_id"],
            substantive_editor_ids=editors,
            can_current_user_approve=can_approve,
            sod_block_reason=block_reason,
            created_at=row["created_at"],
            summary=dict(row["summary_json"] or {}),
            consistency_warnings=consistency_warnings,
            visual_confirmations=visual_confirmations,
            findings=findings_out,
            decision=dict(dec_row) if dec_row else None,
        )


async def grant_sod_exception(
    app_session_factory,
    auth_session_factory,
    *,
    tenant_id: UUID,
    approval_id: UUID,
    granter_user_id: UUID,
    granter_role: str,
    payload: GrantSodExceptionRequest,
    request_id: str | None,
    expected_authz_version: int | None = None,
    session_family_id: UUID | None = None,
) -> SodExceptionGrantResponse:
    """Independently issue a single-use, time-bounded SoD exception grant bound to (person, run, gate, digest)."""
    live_role = await _verify_live_authz(
        auth_session_factory,
        tenant_id=tenant_id,
        actor_user_id=granter_user_id,
        expected_authz_version=expected_authz_version,
        session_family_id=session_family_id,
    )
    if live_role not in _TENANT_WIDE_ROLES:
        raise HTTPException(
            status_code=403,
            detail="Only independent tenant_admin or audit_manager may issue SoD exception grants",
        )
    if granter_user_id == payload.grantee_user_id:
        raise HTTPException(
            status_code=403,
            detail="Cannot issue a SoD exception grant to yourself (APPROVAL_SOD_SELF_GRANT_FORBIDDEN)",
        )

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        ar = (
            await session.execute(
                text(
                    """
                    SELECT id, run_id, gate_revision, status, content_digest_sha256,
                           initiator_user_id, substantive_editor_ids
                    FROM approval_requests
                    WHERE tenant_id = :tid AND id = :aid
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "aid": approval_id},
            )
        ).mappings().one_or_none()
        if ar is None or ar["status"] != "pending":
            raise HTTPException(status_code=404, detail="Pending approval request not found")

        editors = set(ar["substantive_editor_ids"] or [])
        if granter_user_id == ar["initiator_user_id"] or granter_user_id in editors:
            raise HTTPException(
                status_code=403,
                detail="Granter must be independent of the run initiator and substantive editors",
            )

        # Transactional live authz serialization lock held until COMMIT (closes M3 #19)
        await assert_live_authz_in_tx(
            session,
            tenant_id=tenant_id,
            user_id=granter_user_id,
            expected_authz_version=expected_authz_version,
            session_family_id=session_family_id,
            allowed_roles=list(_TENANT_WIDE_ROLES),
        )

        grant_id = new_uuid7()
        expires_at = datetime.now(UTC) + timedelta(minutes=payload.ttl_minutes)
        await session.execute(
            text(
                """
                INSERT INTO sod_exception_grants (
                    tenant_id, id, run_id, gate_revision, content_digest_sha256,
                    grantee_user_id, granted_by_user_id, reason, expires_at
                )
                VALUES (
                    :tid, :gid, :rid, :grev, :digest,
                    :grantee, :granter, :reason, :exp
                )
                """
            ),
            {
                "tid": tenant_id,
                "gid": grant_id,
                "rid": ar["run_id"],
                "grev": int(ar["gate_revision"]),
                "digest": bytes(ar["content_digest_sha256"]),
                "grantee": payload.grantee_user_id,
                "granter": granter_user_id,
                "reason": payload.reason,
                "exp": expires_at,
            },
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
                    'approval.sod_exception_granted', 'sod_exception_grant', :gid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": granter_user_id,
                "gid": grant_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "approval_id": str(approval_id),
                        "run_id": str(ar["run_id"]),
                        "gate_revision": int(ar["gate_revision"]),
                        "grantee_user_id": str(payload.grantee_user_id),
                        "expires_at": expires_at.isoformat(),
                    }
                ),
            },
        )
        return SodExceptionGrantResponse(
            grant_id=grant_id,
            approval_id=approval_id,
            run_id=ar["run_id"],
            gate_revision=int(ar["gate_revision"]),
            content_digest_hex=bytes(ar["content_digest_sha256"]).hex(),
            grantee_user_id=payload.grantee_user_id,
            granted_by_user_id=granter_user_id,
            reason=payload.reason,
            expires_at=expires_at,
        )


def _compute_decision_request_hash(actor_user_id: UUID, approval_id: UUID, payload: ApprovalDecisionRequest) -> str:
    canonical = json.dumps(
        {
            "actor_user_id": str(actor_user_id),
            "approval_id": str(approval_id),
            "payload": payload.model_dump(mode="json"),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


async def submit_approval_decision(
    app_session_factory,
    auth_session_factory,
    *,
    tenant_id: UUID,
    approval_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    is_api_key: bool,
    payload: ApprovalDecisionRequest,
    idempotency_key: str | None,
    request_id: str | None,
    expected_authz_version: int | None = None,
    session_family_id: UUID | None = None,
) -> ApprovalDecisionResponse:
    """Atomically verify live authz + person-level SoD + immutable digest, decide request, and enqueue Outbox resume.

    - Fixed lock order: `audit_runs FOR UPDATE` -> `approval_requests FOR UPDATE` (matches override & cancel).
    - `approve_with_edits` creates a NEW pending approval revision requiring an independent signer (Finding #2).
    - Self-approval requires an independently granted, unexpired `sod_exception_grants` row (Finding #1).
    - Live authz is verified via `sp_auth` BEFORE locking AND re-verified right before committing (Finding #19).
    """
    if is_api_key:
        raise HTTPException(
            status_code=403,
            detail="API keys are strictly forbidden on HITL approval endpoints (APPROVAL_API_KEY_FORBIDDEN)",
        )

    actor_role = await _verify_live_authz(
        auth_session_factory,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        expected_authz_version=expected_authz_version,
        session_family_id=session_family_id,
    )
    if actor_role not in ALLOWED_APPROVER_ROLES:
        raise HTTPException(status_code=403, detail=f"Role '{actor_role}' is not authorized to approve")

    req_hash = _compute_decision_request_hash(actor_user_id, approval_id, payload)

    try:
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            # 1. Resolve target approval & lock `audit_runs` FIRST, then `approval_requests` (Finding #2/#16)
            target_run_id = await session.scalar(
                text("SELECT run_id FROM approval_requests WHERE tenant_id = :tid AND id = :aid"),
                {"tid": tenant_id, "aid": approval_id},
            )
            if target_run_id is None:
                raise HTTPException(status_code=404, detail="Approval request not found")

            run = (
                await session.execute(
                    text(
                        """
                        SELECT id, project_id, status, cancel_requested, evaluation_revision,
                               gate_revision, initiated_by, substantive_editors_json
                        FROM audit_runs
                        WHERE tenant_id = :tid AND id = :rid
                        FOR UPDATE
                        """
                    ),
                    {"tid": tenant_id, "rid": target_run_id},
                )
            ).mappings().one()

            # Authorize project access BEFORE any idempotency replay disclosure (Finding #21)
            if actor_role not in _TENANT_WIDE_ROLES:
                member = await session.scalar(
                    text(
                        """
                        SELECT 1 FROM project_memberships
                        WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid
                        """
                    ),
                    {"tid": tenant_id, "pid": run["project_id"], "uid": actor_user_id},
                )
                if not member:
                    raise HTTPException(status_code=403, detail="No project access to approve this run")

            # Strict actor + resource + payload-hash bound idempotency replay check (Finding #21)
            if idempotency_key:
                existing = (
                    await session.execute(
                        text(
                            """
                            SELECT id, approval_request_id, run_id, gate_revision,
                                   decision, decided_by, sod_policy_version, sod_exception_ref,
                                   request_hash, decided_at
                            FROM approval_decisions
                            WHERE tenant_id = :tid AND idempotency_key = :ikey
                            LIMIT 1
                            """
                        ),
                        {"tid": tenant_id, "ikey": idempotency_key},
                    )
                ).mappings().one_or_none()
                if existing is not None:
                    if (
                        existing["approval_request_id"] != approval_id
                        or existing["decided_by"] != actor_user_id
                        or existing["request_hash"] != req_hash
                        or existing["decision"] != payload.decision
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail="Idempotency-Key reused with conflicting actor, approval, or payload",
                        )
                    return ApprovalDecisionResponse(
                        decision_id=existing["id"],
                        approval_id=existing["approval_request_id"],
                        run_id=existing["run_id"],
                        gate_revision=int(existing["gate_revision"]),
                        decision=str(existing["decision"]),
                        decided_by=existing["decided_by"],
                        sod_policy_version=str(existing["sod_policy_version"]),
                        degraded_strict_sod=bool(existing["sod_exception_ref"]),
                        idempotent_replay=True,
                        decided_at=existing["decided_at"],
                    )

            ar = (
                await session.execute(
                    text(
                        """
                        SELECT id, run_id, gate_revision, status,
                               content_digest_sha256, expected_checkpoint_id,
                               initiator_user_id, substantive_editor_ids
                        FROM approval_requests
                        WHERE tenant_id = :tid AND id = :aid
                        FOR UPDATE
                        """
                    ),
                    {"tid": tenant_id, "aid": approval_id},
                )
            ).mappings().one()

            if ar["status"] != "pending":
                raise HTTPException(
                    status_code=409,
                    detail=f"Approval request is in status '{ar['status']}' and cannot be decided",
                )
            if run["status"] != "awaiting_approval" or bool(run["cancel_requested"]):
                raise HTTPException(
                    status_code=409,
                    detail=f"Audit run is in status '{run['status']}' (cancel_requested={run['cancel_requested']}) and cannot accept approval",
                )

            expected_digest_hex = bytes(ar["content_digest_sha256"]).hex()
            if payload.content_digest_hex.strip().lower() != expected_digest_hex.lower():
                raise HTTPException(
                    status_code=409,
                    detail="Approval content_digest_sha256 mismatch; package changed since snapshot (APPROVAL_CONTENT_DIGEST_MISMATCH)",
                )

            # Finding #2: Substantive reviewer edits MUST create a new version requiring an independent signer!
            if payload.decision == "approve_with_edits":
                if not payload.edits:
                    raise HTTPException(
                        status_code=422,
                        detail="approve_with_edits requires at least one substantive finding edit",
                    )
                # Final live authz re-check before mutating (Finding #19)
                live_role_commit = await _verify_live_authz(
                    auth_session_factory,
                    tenant_id=tenant_id,
                    actor_user_id=actor_user_id,
                    expected_authz_version=expected_authz_version,
                    session_family_id=session_family_id,
                )
                if live_role_commit not in ALLOWED_APPROVER_ROLES:
                    raise HTTPException(status_code=403, detail="Approver role revoked before commit")

                for ed in payload.edits:
                    res = await session.execute(
                        text(
                            """
                            UPDATE audit_findings
                            SET final_verdict = :fv,
                                final_severity = :fs,
                                is_human_overridden = true,
                                override_notes = :notes,
                                overridden_by = :actor,
                                updated_at = clock_timestamp()
                            WHERE tenant_id = :tid AND run_id = :rid AND id = :fid
                            """
                        ),
                        {
                            "tid": tenant_id,
                            "rid": ar["run_id"],
                            "fid": ed.finding_id,
                            "fv": ed.final_verdict,
                            "fs": ed.final_severity,
                            "notes": ed.override_notes,
                            "actor": actor_user_id,
                        },
                    )
                    if res.rowcount == 0:
                        raise HTTPException(status_code=404, detail=f"Finding {ed.finding_id} not found in run")

                # Record editing reviewer in cumulative substantive editors list
                editors_set = {UUID(str(x)) for x in (ar["substantive_editor_ids"] or [])}
                editors_set.update(UUID(str(x)) for x in (run["substantive_editors_json"] or []))
                editors_set.add(actor_user_id)
                editors_list = sorted(editors_set, key=str)

                pkg, new_digest, new_score, new_tier = await build_canonical_approval_package(
                    session,
                    tenant_id=tenant_id,
                    run_id=ar["run_id"],
                    evaluation_revision=int(run["evaluation_revision"]),
                )
                new_gate_rev = int(run["gate_revision"]) + 1
                new_ar_id = new_uuid7()

                await session.execute(
                    text(
                        """
                        UPDATE approval_requests
                        SET status = 'invalidated',
                            invalidated_reason = 'superseded_by_reviewer_edits',
                            superseded_by_request_id = :new_aid,
                            updated_at = clock_timestamp()
                        WHERE tenant_id = :tid AND id = :aid AND status = 'pending'
                        """
                    ),
                    {"tid": tenant_id, "aid": approval_id, "new_aid": new_ar_id},
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO approval_requests (
                            tenant_id, id, run_id, gate_revision, status,
                            content_digest_sha256, expected_checkpoint_id,
                            initiator_user_id, substantive_editor_ids,
                            summary_json, package_snapshot_json, visual_confirmations_json
                        )
                        VALUES (
                            :tid, :new_aid, :rid, :grev, 'pending',
                            :digest, :cpid,
                            :init_by, CAST(:editors AS uuid[]),
                            CAST(:summary AS jsonb), CAST(:pkg AS jsonb), CAST(:vc AS jsonb)
                        )
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "new_aid": new_ar_id,
                        "rid": ar["run_id"],
                        "grev": new_gate_rev,
                        "digest": new_digest,
                        "cpid": ar["expected_checkpoint_id"],
                        "init_by": ar["initiator_user_id"],
                        "editors": editors_list,
                        "summary": json.dumps(
                            {
                                "overall_score": str(new_score),
                                "risk_tier": new_tier,
                                "finding_count": len(pkg["findings"]),
                                "consistency_warning_count": len(pkg["consistency_warnings"]),
                                "edited_by": str(actor_user_id),
                                "requires_independent_approval": True,
                            }
                        ),
                        "pkg": json.dumps(pkg, ensure_ascii=False),
                        "vc": json.dumps(pkg.get("visual_confirmations") or []),
                    },
                )
                await session.execute(
                    text(
                        """
                        UPDATE audit_runs
                        SET gate_revision = :grev,
                            current_approval_request_id = :new_aid,
                            overall_score = :sc,
                            risk_tier = :rt,
                            substantive_editors_json = CAST(:ed_json AS jsonb),
                            updated_at = clock_timestamp()
                        WHERE tenant_id = :tid AND id = :rid
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "rid": ar["run_id"],
                        "grev": new_gate_rev,
                        "new_aid": new_ar_id,
                        "sc": new_score,
                        "rt": new_tier,
                        "ed_json": json.dumps([str(x) for x in editors_list]),
                    },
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
                            'approval.edits_created_new_revision', 'approval_request', :new_aid, :req_id, CAST(:payload AS jsonb)
                        )
                        """
                    ),
                    {
                        "id": new_uuid7(),
                        "tid": tenant_id,
                        "actor": actor_user_id,
                        "new_aid": new_ar_id,
                        "req_id": request_id,
                        "payload": json.dumps(
                            {
                                "superseded_approval_id": str(approval_id),
                                "new_approval_id": str(new_ar_id),
                                "new_gate_revision": new_gate_rev,
                                "new_content_digest_hex": new_digest.hex(),
                            }
                        ),
                    },
                )
                return ApprovalDecisionResponse(
                    decision_id=None,
                    approval_id=approval_id,
                    run_id=ar["run_id"],
                    gate_revision=new_gate_rev,
                    decision="approve_with_edits",
                    decided_by=actor_user_id,
                    sod_policy_version=SOD_POLICY_VERSION,
                    degraded_strict_sod=False,
                    resume_job_id=None,
                    idempotent_replay=False,
                    requires_independent_approval=True,
                    superseded_by_approval_id=new_ar_id,
                    new_content_digest_hex=new_digest.hex(),
                    decided_at=datetime.now(UTC),
                )

            # Combine pre-gate and gate substantive editors for strict SoD check (Finding #19)
            all_editors = sorted(
                {UUID(str(x)) for x in (ar["substantive_editor_ids"] or [])}
                | {UUID(str(x)) for x in (run["substantive_editors_json"] or [])},
                key=str,
            )

            # Finding #1: Validate independent, unexpired, single-use SoD exception grant inside DB transaction!
            validated_grant_id: UUID | None = None
            is_self = actor_user_id == ar["initiator_user_id"] or actor_user_id in set(all_editors)
            if is_self and payload.sod_exception_ref:
                try:
                    candidate_gid = UUID(payload.sod_exception_ref.strip())
                except ValueError:
                    raise HTTPException(
                        status_code=403,
                        detail="Invalid SoD exception grant reference; independent pre-authorized grant UUID required (APPROVAL_SOD_VIOLATION)",
                    ) from None

                grant = (
                    await session.execute(
                        text(
                            """
                            SELECT id, granted_by_user_id, grantee_user_id, content_digest_sha256,
                                   expires_at, used_at
                            FROM sod_exception_grants
                            WHERE tenant_id = :tid
                              AND id = :gid
                              AND run_id = :rid
                              AND gate_revision = :grev
                            FOR UPDATE
                            """
                        ),
                        {
                            "tid": tenant_id,
                            "gid": candidate_gid,
                            "rid": ar["run_id"],
                            "grev": int(ar["gate_revision"]),
                        },
                    )
                ).mappings().one_or_none()
                now_utc = datetime.now(UTC)
                if (
                    grant is None
                    or grant["grantee_user_id"] != actor_user_id
                    or grant["granted_by_user_id"] == actor_user_id
                    or grant["granted_by_user_id"] == ar["initiator_user_id"]
                    or grant["granted_by_user_id"] in set(all_editors)
                    or bytes(grant["content_digest_sha256"]).hex().lower() != expected_digest_hex.lower()
                    or grant["used_at"] is not None
                    or grant["expires_at"] <= now_utc
                ):
                    raise HTTPException(
                        status_code=403,
                        detail="SoD exception grant is missing, expired, already used, mismatched, or not independently authorized (APPROVAL_SOD_VIOLATION)",
                    )
                validated_grant_id = grant["id"]

            sod_result = assert_sod_compliant(
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                is_api_key=is_api_key,
                initiator_user_id=ar["initiator_user_id"],
                substantive_editor_ids=all_editors,
                expected_digest_hex=expected_digest_hex,
                submitted_digest_hex=payload.content_digest_hex,
                validated_exception_grant_id=validated_grant_id,
            )

            # Transactional live authz serialization lock held until COMMIT (closes M3 #19)
            await assert_live_authz_in_tx(
                session,
                tenant_id=tenant_id,
                user_id=actor_user_id,
                expected_authz_version=expected_authz_version,
                session_family_id=session_family_id,
                allowed_roles=list(ALLOWED_APPROVER_ROLES),
            )

            # Conditional pending -> decided transition
            upd = await session.execute(
                text(
                    """
                    UPDATE approval_requests
                    SET status = 'decided', updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :aid AND status = 'pending'
                    """
                ),
                {"tid": tenant_id, "aid": approval_id},
            )
            if upd.rowcount != 1:
                raise HTTPException(status_code=409, detail="Concurrent approval decision conflict")

            # Finding #16: Require awaiting_approval -> resuming match exactly 1 row & not cancelled!
            run_upd = await session.execute(
                text(
                    """
                    UPDATE audit_runs
                    SET status = 'resuming', updated_at = clock_timestamp()
                    WHERE tenant_id = :tid
                      AND id = :rid
                      AND status = 'awaiting_approval'
                      AND cancel_requested = false
                    """
                ),
                {"tid": tenant_id, "rid": ar["run_id"]},
            )
            if run_upd.rowcount != 1:
                raise HTTPException(
                    status_code=409,
                    detail="Audit run is no longer awaiting approval (cancelled or concurrently resumed)",
                )

            decision_id = new_uuid7()
            dec_row = (
                await session.execute(
                    text(
                        """
                        INSERT INTO approval_decisions (
                            tenant_id, id, approval_request_id, run_id, gate_revision,
                            decision, decided_by, sod_policy_version, sod_exception_ref,
                            edits_json, comment, idempotency_key, request_hash
                        )
                        VALUES (
                            :tid, :did, :aid, :rid, :grev,
                            :dec, :actor, :sod_ver, :sod_exc,
                            CAST(:edits AS jsonb), :comment, :ikey, :rhash
                        )
                        RETURNING decided_at
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "did": decision_id,
                        "aid": approval_id,
                        "rid": ar["run_id"],
                        "grev": ar["gate_revision"],
                        "dec": payload.decision,
                        "actor": actor_user_id,
                        "sod_ver": sod_result["sod_policy_version"],
                        "sod_exc": sod_result["sod_exception_ref"],
                        "edits": json.dumps([]),
                        "comment": payload.comment,
                        "ikey": idempotency_key,
                        "rhash": req_hash,
                    },
                )
            ).mappings().one()

            if validated_grant_id is not None:
                await session.execute(
                    text(
                        """
                        UPDATE sod_exception_grants
                        SET used_at = clock_timestamp(), used_by_decision_id = :did
                        WHERE tenant_id = :tid AND id = :gid AND used_at IS NULL
                        """
                    ),
                    {"tid": tenant_id, "gid": validated_grant_id, "did": decision_id},
                )

            # Enqueue atomic resume background_job + job_step + Outbox event in SAME transaction (ADR-007, Finding #17)
            resume_job_id = new_uuid7()
            resume_step_id = new_uuid7()
            outbox_id = new_uuid7()
            resume_payload = {
                "tenant_id": str(tenant_id),
                "run_id": str(ar["run_id"]),
                "approval_request_id": str(approval_id),
                "gate_revision": int(ar["gate_revision"]),
                "decision_id": str(decision_id),
                "expected_checkpoint_id": ar["expected_checkpoint_id"],
                "job_id": str(resume_job_id),
                "step_id": str(resume_step_id),
                "job_type": "audit_run_resume",
                "step_key": "resume_audit_run",
            }
            await session.execute(
                text(
                    """
                    INSERT INTO background_jobs (
                        tenant_id, id, job_type, resource_pool, resource_id, status, progress_pct, stage
                    )
                    VALUES (
                        :tid, :jid, 'audit_run_resume', 'audit', :rid, 'queued', 0, 'admitted'
                    )
                    """
                ),
                {"tid": tenant_id, "jid": resume_job_id, "rid": ar["run_id"]},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO job_steps (
                        tenant_id, id, job_id, step_key, status, payload_json
                    )
                    VALUES (
                        :tid, :sid, :jid, 'resume_audit_run', 'queued', CAST(:payload AS jsonb)
                    )
                    """
                ),
                {"tid": tenant_id, "sid": resume_step_id, "jid": resume_job_id, "payload": json.dumps(resume_payload)},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO outbox_events (
                        tenant_id, id, event_type, target_queue, payload_json, status
                    )
                    VALUES (
                        :tid, :oid, 'approval.decision_resume', 'audit', CAST(:payload AS jsonb), 'pending'
                    )
                    """
                ),
                {"tid": tenant_id, "oid": outbox_id, "payload": json.dumps(resume_payload)},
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
                        'approval.decided', 'approval_request', :aid, :req_id, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "actor": actor_user_id,
                    "aid": approval_id,
                    "req_id": request_id,
                    "payload": json.dumps(
                        {
                            "run_id": str(ar["run_id"]),
                            "gate_revision": int(ar["gate_revision"]),
                            "decision": payload.decision,
                            "degraded_strict_sod": sod_result["degraded_strict_sod"],
                            "sod_exception_ref": sod_result["sod_exception_ref"],
                        }
                    ),
                },
            )

            return ApprovalDecisionResponse(
                decision_id=decision_id,
                approval_id=approval_id,
                run_id=ar["run_id"],
                gate_revision=int(ar["gate_revision"]),
                decision=payload.decision,
                decided_by=actor_user_id,
                sod_policy_version=sod_result["sod_policy_version"],
                degraded_strict_sod=sod_result["degraded_strict_sod"],
                resume_job_id=resume_job_id,
                idempotent_replay=False,
                decided_at=dec_row["decided_at"],
            )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Duplicate approval decision for this gate_revision or Idempotency-Key",
        ) from exc
