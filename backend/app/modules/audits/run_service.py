"""Audit Runs service: manifest freezing, durable SSE, findings override, visual review & immutable attestations."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.metadata
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import UUID

import redis.asyncio as aioredis
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.approval_package import build_canonical_approval_package
from app.core.certificate_conflicts import warning_messages
from app.core.db.evidence_access import (
    fetch_project_active_version_ids,
    frozen_manifest_document_version_ids,
)
from app.core.db.tenant import tenant_transaction
from app.core.errors import ProblemHTTPException
from app.core.ids import new_uuid7
from app.modules.audits.run_schemas import (
    AuditRunDetailResponse,
    AuditRunSummary,
    ChecklistEvaluationItem,
    FindingOverrideRequest,
    MissingEvidenceAttestationRequest,
    MissingEvidenceAttestationResponse,
    RunCitationItem,
    RunFindingItem,
    StartAuditRunRequest,
    VisualReviewConfirmRequest,
)
from app.modules.audits.workflow.audit_graph_v1 import (
    GRAPH_VERSION_V1,
    SERIALIZER_FORMAT_VERSION_V1,
    STATE_SCHEMA_VERSION_V1,
)

_TENANT_WIDE_ROLES = frozenset({"tenant_admin", "audit_manager"})
TERMINAL_RUN_STATUSES = frozenset({"completed", "failed", "cancelled", "migration_required"})


def installed_langgraph_version() -> str:
    return importlib.metadata.version("langgraph")


def run_channel_name(tenant_id: UUID, run_id: UUID) -> str:
    return f"sp:runs:{tenant_id}:{run_id}"


async def append_run_stream_event(
    session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    event_type: str,
    payload: dict,
) -> int:
    """Atomically allocate monotonic per-run sequence number via locked counter on audit_runs (Finding #22)."""
    seq = int(
        await session.scalar(
            text(
                """
                UPDATE audit_runs
                SET last_event_seq = last_event_seq + 1
                WHERE tenant_id = :tid AND id = :rid
                RETURNING last_event_seq
                """
            ),
            {"tid": tenant_id, "rid": run_id},
        )
        or 1
    )
    enriched = {"schema_version": "1.0", "seq": seq, "run_id": str(run_id), **payload}
    await session.execute(
        text(
            """
            INSERT INTO run_stream_events (tenant_id, run_id, seq, event_type, payload_json)
            VALUES (:tid, :rid, :seq, :etype, CAST(:payload AS jsonb))
            """
        ),
        {
            "tid": tenant_id,
            "rid": run_id,
            "seq": seq,
            "etype": event_type,
            "payload": json.dumps(enriched, default=str),
        },
    )
    return seq


async def _assert_project_access(
    session, *, tenant_id: UUID, project_id: UUID, actor_user_id: UUID, actor_role: str
) -> None:
    exists = await session.scalar(
        text(
            """
            SELECT 1 FROM audit_projects
            WHERE tenant_id = :tid AND id = :pid AND deleted_at IS NULL
            """
        ),
        {"tid": tenant_id, "pid": project_id},
    )
    if not exists:
        raise HTTPException(status_code=404, detail="Audit project not found")
    if actor_role in _TENANT_WIDE_ROLES:
        return
    member = await session.scalar(
        text(
            """
            SELECT 1 FROM project_memberships
            WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid
            """
        ),
        {"tid": tenant_id, "pid": project_id, "uid": actor_user_id},
    )
    if not member:
        raise HTTPException(status_code=403, detail="No authorization to access this audit project")


async def _assert_run_access(
    session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    for_update: bool = False,
) -> dict:
    lock_clause = " FOR UPDATE" if for_update else ""
    row = (
        await session.execute(
            text(
                f"""
                SELECT id, project_id, status, graph_version, state_schema_version,
                       rules_version, model_config_version, evaluation_revision, gate_revision,
                       overall_score, risk_tier, settled_usd, reserved_usd,
                       settled_tokens, reserved_tokens, overage_frozen, initiated_by,
                       frozen_manifest_json, last_event_seq, consistency_warnings_json,
                       substantive_editors_json, cancel_requested, current_approval_request_id,
                       created_at, completed_at
                FROM audit_runs
                WHERE tenant_id = :tid AND id = :rid{lock_clause}
                """
            ),
            {"tid": tenant_id, "rid": run_id},
        )
    ).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Audit run not found")
    await _assert_project_access(
        session,
        tenant_id=tenant_id,
        project_id=row["project_id"],
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    return dict(row)


def _start_run_request_hash(actor_user_id: UUID, project_id: UUID, payload: StartAuditRunRequest) -> str:
    canonical = json.dumps(
        {
            "actor_user_id": str(actor_user_id),
            "project_id": str(project_id),
            "payload": payload.model_dump(mode="json"),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


async def start_audit_run(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: StartAuditRunRequest,
    idempotency_key: str | None,
    request_id: str | None,
) -> AuditRunSummary:
    """Create a deterministic version-pinned audit run over a frozen project manifest (ADR-006/007)."""
    req_hash = _start_run_request_hash(actor_user_id, project_id, payload)
    try:
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            await _assert_project_access(
                session,
                tenant_id=tenant_id,
                project_id=project_id,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
            )

            # Finding #21: Bind idempotency key to actor, project_id, AND canonical request hash!
            if idempotency_key:
                existing = (
                    await session.execute(
                        text(
                            """
                            SELECT id, project_id, status, graph_version, state_schema_version,
                                   rules_version, model_config_version, evaluation_revision, gate_revision,
                                   overall_score, risk_tier, settled_usd, reserved_usd,
                                   settled_tokens, reserved_tokens, overage_frozen, initiated_by,
                                   request_hash, created_at, completed_at
                            FROM audit_runs
                            WHERE tenant_id = :tid AND idempotency_key = :ikey
                            LIMIT 1
                            """
                        ),
                        {"tid": tenant_id, "ikey": idempotency_key},
                    )
                ).mappings().one_or_none()
                if existing is not None:
                    if (
                        existing["project_id"] != project_id
                        or existing["initiated_by"] != actor_user_id
                        or existing["request_hash"] != req_hash
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail="Idempotency-Key reused with conflicting project, actor, or run parameters",
                        )
                    ex_dict = dict(existing)
                    ex_dict.pop("request_hash", None)
                    return AuditRunSummary(**ex_dict)

            checklist_rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, item_code, title, requirement_text, weight, severity_default,
                               allow_missing_evidence_fail, required_doc_types, rule_version, ordinal
                        FROM project_checklist_items
                        WHERE tenant_id = :tid AND project_id = :pid
                        ORDER BY ordinal ASC, item_code ASC
                        """
                    ),
                    {"tid": tenant_id, "pid": project_id},
                )
            ).mappings().all()

            if not checklist_rows:
                default_item_id = new_uuid7()
                await session.execute(
                    text(
                        """
                        INSERT INTO project_checklist_items (
                            tenant_id, id, project_id, item_code, title, requirement_text,
                            weight, severity_default, allow_missing_evidence_fail,
                            required_doc_types, rule_version, ordinal
                        )
                        VALUES (
                            :tid, :id, :pid, 'STD-01', 'ISO Quality Management Certification',
                            'Verify active ISO 9001 / quality certification, validity date, and compliance status.',
                            100.00, 'major', false, ARRAY['certificate'], 'rules-v1', 1
                        )
                        """
                    ),
                    {"tid": tenant_id, "id": default_item_id, "pid": project_id},
                )
                checklist_rows = (
                    await session.execute(
                        text(
                            """
                            SELECT id, item_code, title, requirement_text, weight, severity_default,
                                   allow_missing_evidence_fail, required_doc_types, rule_version, ordinal
                            FROM project_checklist_items
                            WHERE tenant_id = :tid AND project_id = :pid
                            ORDER BY ordinal ASC
                            """
                        ),
                        {"tid": tenant_id, "pid": project_id},
                    )
                ).mappings().all()

            doc_rows = (
                await session.execute(
                    text(
                        """
                        SELECT dv.id AS version_id, dv.document_id, d.title, dv.version_number,
                               dv.original_filename, dv.content_sha256, dv.upload_status,
                               latest.id AS parse_id, latest.parse_status, latest.page_count, latest.ocr_model_version
                        FROM project_document_versions pdv
                        JOIN document_versions dv
                          ON dv.tenant_id = pdv.tenant_id AND dv.id = pdv.document_version_id
                        JOIN documents d
                          ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                        LEFT JOIN LATERAL (
                            SELECT id, parse_status, page_count, ocr_model_version
                            FROM document_parses dp
                            WHERE dp.tenant_id = dv.tenant_id AND dp.document_version_id = dv.id
                            ORDER BY dp.created_at DESC
                            LIMIT 1
                        ) latest ON true
                        WHERE pdv.tenant_id = :tid
                          AND pdv.project_id = :pid
                          AND pdv.status = 'active'
                          AND d.deleted_at IS NULL
                          AND dv.upload_status = 'ready'
                        FOR SHARE OF d, dv
                        """
                    ),
                    {"tid": tenant_id, "pid": project_id},
                )
            ).mappings().all()

            # Server-side parse readiness gate before freezing the run manifest!
            if doc_rows:
                not_complete = [
                    f"{d['original_filename']} ({d['parse_status'] or 'pending'})"
                    for d in doc_rows
                    if (d["parse_status"] or "pending") != "complete"
                ]
                usable = [
                    d for d in doc_rows if (d["parse_status"] or "pending") in ("complete", "partial")
                ]
                if payload.readiness_mode == "strict" and not_complete:
                    raise ProblemHTTPException(
                        status_code=409,
                        detail=(
                            "One or more linked documents have not completed parsing: "
                            f"{', '.join(not_complete[:5])}. Wait for parsing or explicitly confirm "
                            "degraded launch."
                        ),
                        code="EVIDENCE_NOT_READY",
                    )
                if payload.readiness_mode == "allow_degraded" and not usable:
                    raise ProblemHTTPException(
                        status_code=409,
                        detail=(
                            "No linked document has a usable parse (complete/partial); "
                            "cannot start degraded audit run."
                        ),
                        code="EVIDENCE_NOT_READY",
                    )

            frozen_manifest = {
                "manifest_version": "1.1",
                "project_id": str(project_id),
                "checklist_items": [
                    {
                        "id": str(c["id"]),
                        "item_code": c["item_code"],
                        "title": c["title"],
                        "requirement_text": c["requirement_text"],
                        "weight": str(c["weight"] or "10.00"),
                        "severity_default": c["severity_default"] or "major",
                        "allow_missing_evidence_fail": bool(c["allow_missing_evidence_fail"]),
                        "required_doc_types": list(c["required_doc_types"] or []),
                        "rule_version": c["rule_version"],
                    }
                    for c in checklist_rows
                ],
                "documents": [
                    {
                        "document_id": str(d["document_id"]),
                        "version_id": str(d["version_id"]),
                        "version_number": int(d["version_number"]),
                        "original_filename": d["original_filename"],
                        "sha256_hex": bytes(d["content_sha256"]).hex(),
                        "parse_id": str(d["parse_id"]) if d["parse_id"] else None,
                        "parse_status": d["parse_status"] or "pending",
                        "page_count": int(d["page_count"] or 0),
                        "ocr_model_version": d["ocr_model_version"],
                    }
                    for d in doc_rows
                ],
            }
            manifest_canonical = json.dumps(frozen_manifest, sort_keys=True, separators=(",", ":")).encode()
            frozen_manifest["manifest_sha256_hex"] = hashlib.sha256(manifest_canonical).hexdigest()

            egress_row = (
                await session.execute(
                    text(
                        """
                        SELECT default_provider, default_model_version
                        FROM tenant_egress_policies
                        WHERE tenant_id = :tid
                        """
                    ),
                    {"tid": tenant_id},
                )
            ).mappings().one_or_none()
            selected_provider = (
                str(egress_row["default_provider"]) if egress_row and egress_row.get("default_provider") else "local_deterministic"
            )
            selected_model_version = (
                str(egress_row["default_model_version"])
                if egress_row and egress_row.get("default_model_version")
                else "sp-audit-rules-v1"
            )

            run_id = new_uuid7()
            lg_ver = installed_langgraph_version()
            run_row = (
                await session.execute(
                    text(
                        """
                        INSERT INTO audit_runs (
                            tenant_id, id, project_id, status, graph_version, state_schema_version,
                            langgraph_pkg_version, serializer_format_version, rules_version,
                            prompt_version, model_config_version, selected_provider, selected_model_version,
                            frozen_manifest_json, budget_cap_usd, budget_cap_tokens,
                            idempotency_key, request_hash, initiated_by
                        )
                        VALUES (
                            :tid, :rid, :pid, 'queued', :gver, :sver,
                            :lgver, :ser_ver, 'rules-v1',
                            'prompt-v1', :mver, :sprov, :smodel,
                            CAST(:manifest AS jsonb), :bcap_usd, :bcap_tok,
                            :ikey, :rhash, :actor
                        )
                        RETURNING id, project_id, status, graph_version, state_schema_version,
                                  rules_version, model_config_version, evaluation_revision, gate_revision,
                                  overall_score, risk_tier, settled_usd, reserved_usd,
                                  settled_tokens, reserved_tokens, overage_frozen, initiated_by,
                                  created_at, completed_at
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "rid": run_id,
                        "pid": project_id,
                        "gver": GRAPH_VERSION_V1,
                        "sver": STATE_SCHEMA_VERSION_V1,
                        "lgver": lg_ver,
                        "ser_ver": SERIALIZER_FORMAT_VERSION_V1,
                        "mver": payload.model_config_version,
                        "sprov": selected_provider,
                        "smodel": selected_model_version,
                        "manifest": json.dumps(frozen_manifest),
                        "bcap_usd": payload.budget_cap_usd,
                        "bcap_tok": payload.budget_cap_tokens,
                        "ikey": idempotency_key,
                        "rhash": req_hash,
                        "actor": actor_user_id,
                    },
                )
            ).mappings().one()

            job_id = new_uuid7()
            step_id = new_uuid7()
            await session.execute(
                text(
                    """
                    INSERT INTO background_jobs (
                        tenant_id, id, job_type, resource_pool, resource_id, status, progress_pct, stage
                    )
                    VALUES (
                        :tid, :jid, 'audit_run', 'audit', :rid, 'pending_admission', 0, 'pending_admission'
                    )
                    """
                ),
                {"tid": tenant_id, "jid": job_id, "rid": run_id},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO job_steps (
                        tenant_id, id, job_id, step_key, status, payload_json
                    )
                    VALUES (
                        :tid, :sid, :jid, 'execute_audit_run', 'queued', CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "tid": tenant_id,
                    "sid": step_id,
                    "jid": job_id,
                    "payload": json.dumps(
                        {
                            "run_id": str(run_id),
                            "project_id": str(project_id),
                            "job_type": "audit_run",
                            "step_key": "execute_audit_run",
                        }
                    ),
                },
            )
            await append_run_stream_event(
                session,
                tenant_id=tenant_id,
                run_id=run_id,
                event_type="run_snapshot",
                payload={"status": "queued", "progress_pct": 0, "graph_version": GRAPH_VERSION_V1},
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
                        'audit_run.started', 'audit_run', :rid, :req_id, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "actor": actor_user_id,
                    "rid": run_id,
                    "req_id": request_id,
                    "payload": json.dumps(
                        {
                            "project_id": str(project_id),
                            "manifest_sha256": frozen_manifest["manifest_sha256_hex"],
                            "checklist_count": len(frozen_manifest["checklist_items"]),
                            "document_count": len(frozen_manifest["documents"]),
                        }
                    ),
                },
            )
            return AuditRunSummary(**dict(run_row), job_id=job_id)
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Concurrent audit run idempotency conflict") from exc


async def list_project_runs(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> list[AuditRunSummary]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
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
                    SELECT r.id, r.project_id, r.status, r.graph_version, r.state_schema_version,
                           r.rules_version, r.model_config_version, r.evaluation_revision, r.gate_revision,
                           r.overall_score, r.risk_tier, r.settled_usd, r.reserved_usd,
                           r.settled_tokens, r.reserved_tokens, r.overage_frozen, r.initiated_by,
                           r.created_at, r.completed_at, j.id AS job_id
                    FROM audit_runs r
                    LEFT JOIN LATERAL (
                        SELECT id FROM background_jobs bj
                        WHERE bj.tenant_id = r.tenant_id AND bj.resource_id = r.id
                        ORDER BY bj.created_at DESC
                        LIMIT 1
                    ) j ON true
                    WHERE r.tenant_id = :tid AND r.project_id = :pid
                    ORDER BY r.created_at DESC
                    LIMIT 50
                    """
                ),
                {"tid": tenant_id, "pid": project_id},
            )
        ).mappings().all()
        return [AuditRunSummary(**dict(r)) for r in rows]


async def get_run_detail(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> AuditRunDetailResponse:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        run = await _assert_run_access(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )
        eval_rows = (
            await session.execute(
                text(
                    """
                    SELECT ce.id, ce.checklist_item_id, pci.item_code, pci.title AS item_title,
                           ce.evaluation_revision, ce.status, ce.retrieval_status,
                           ce.citation_verification_status, ce.evidence_coverage_status,
                           ce.business_verdict, ce.severity, ce.rationale, ce.recommended_capa,
                           ce.attempt, ce.generation
                    FROM checklist_evaluations ce
                    JOIN project_checklist_items pci
                      ON pci.tenant_id = ce.tenant_id AND pci.id = ce.checklist_item_id
                    WHERE ce.tenant_id = :tid AND ce.run_id = :rid
                    ORDER BY ce.evaluation_revision DESC, pci.ordinal ASC
                    """
                ),
                {"tid": tenant_id, "rid": run_id},
            )
        ).mappings().all()

        pending_approval = await session.scalar(
            text(
                """
                SELECT id FROM approval_requests
                WHERE tenant_id = :tid AND run_id = :rid AND status = 'pending'
                ORDER BY gate_revision DESC
                LIMIT 1
                """
            ),
            {"tid": tenant_id, "rid": run_id},
        )
        report_ids = list(
            (
                await session.execute(
                    text(
                        """
                        SELECT id FROM audit_reports
                        WHERE tenant_id = :tid AND run_id = :rid
                        ORDER BY report_revision DESC
                        """
                    ),
                    {"tid": tenant_id, "rid": run_id},
                )
            ).scalars().all()
        )
        manifest = dict(run.pop("frozen_manifest_json") or {})
        snapshot_seq = int(run.pop("last_event_seq", 0) or 0)
        consistency_warnings = list(run.pop("consistency_warnings_json", None) or [])
        documents = manifest.get("documents") or []
        if documents:
            version_ids_by_document = [frozen_manifest_document_version_ids(doc) for doc in documents]
            active_ids = await fetch_project_active_version_ids(
                session,
                tenant_id=tenant_id,
                project_id=run["project_id"],
                version_ids=set().union(*version_ids_by_document),
            )
            if any(not version_ids <= active_ids for version_ids in version_ids_by_document):
                manifest["documents"] = [
                    doc if version_ids <= active_ids else {"redacted": True}
                    for doc, version_ids in zip(documents, version_ids_by_document, strict=True)
                ]
                consistency_warnings = []
        run.pop("substantive_editors_json", None)
        run.pop("cancel_requested", None)
        run.pop("current_approval_request_id", None)

        return AuditRunDetailResponse(
            **run,
            snapshot_seq=snapshot_seq,
            consistency_warnings=warning_messages(consistency_warnings),
            certificate_conflicts=[w for w in consistency_warnings if isinstance(w, dict)],
            frozen_manifest=manifest,
            evaluations=[ChecklistEvaluationItem(**dict(er)) for er in eval_rows],
            pending_approval_id=pending_approval,
            report_ids=report_ids,
        )


async def list_run_findings(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> list[RunFindingItem]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        run = await _assert_run_access(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )
        f_rows = (
            await session.execute(
                text(
                    """
                    SELECT af.id AS finding_id, af.checklist_item_id, pci.item_code,
                           pci.title AS item_title, af.evaluation_id,
                           af.ai_verdict, af.final_verdict, af.ai_severity, af.final_severity,
                           ce.retrieval_status, ce.citation_verification_status, ce.evidence_coverage_status,
                           af.title, af.summary, af.is_human_overridden, af.override_notes, af.overridden_by,
                           af.attestation_id, af.visual_review_confirmed_by, af.visual_review_crop_ref
                    FROM audit_findings af
                    JOIN project_checklist_items pci
                      ON pci.tenant_id = af.tenant_id AND pci.id = af.checklist_item_id
                    JOIN checklist_evaluations ce
                      ON ce.tenant_id = af.tenant_id AND ce.id = af.evaluation_id
                    WHERE af.tenant_id = :tid
                      AND af.run_id = :rid
                      AND ce.evaluation_revision = :erev
                    ORDER BY pci.ordinal ASC, af.created_at ASC
                    """
                ),
                {"tid": tenant_id, "rid": run_id, "erev": int(run["evaluation_revision"])},
            )
        ).mappings().all()

        # Finding #8: Enforce live project_document_versions authorization on citation disclosure!
        c_rows = (
            await session.execute(
                text(
                    """
                    SELECT ec.id AS citation_id, ec.finding_id, dv.document_id,
                           ec.document_version_id, dv.original_filename,
                           ec.parse_id, ec.chunk_id, ec.citation_kind,
                           ec.server_excerpt, ec.verification_status,
                           ec.anchor_json, ec.verification_detail_json,
                           pdv.status = 'active' AND dv.upload_status = 'ready'
                               AND d.deleted_at IS NULL AND ap.deleted_at IS NULL AS is_authorized
                    FROM evidence_citations ec
                    JOIN audit_findings af ON af.tenant_id = ec.tenant_id AND af.id = ec.finding_id
                    JOIN checklist_evaluations ce ON ce.tenant_id = af.tenant_id AND ce.id = af.evaluation_id
                    JOIN document_versions dv ON dv.tenant_id = ec.tenant_id AND dv.id = ec.document_version_id
                    JOIN documents d ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    JOIN audit_projects ap ON ap.tenant_id = ec.tenant_id AND ap.id = :pid
                    LEFT JOIN project_document_versions pdv
                      ON pdv.tenant_id = ec.tenant_id
                     AND pdv.project_id = :pid
                     AND pdv.document_version_id = ec.document_version_id
                    WHERE ec.tenant_id = :tid
                      AND af.run_id = :rid
                      AND ce.evaluation_revision = :erev
                    ORDER BY ec.created_at ASC
                    """
                ),
                {"tid": tenant_id, "rid": run_id, "pid": run["project_id"], "erev": int(run["evaluation_revision"])},
            )
        ).mappings().all()

        by_finding: dict[UUID, list[RunCitationItem]] = {}
        for cr in c_rows:
            is_auth = bool(cr["is_authorized"])
            by_finding.setdefault(cr["finding_id"], []).append(
                RunCitationItem(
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
                    verification_detail=dict(cr["verification_detail_json"] or {}) if is_auth else {"redacted": True},
                    redacted=not is_auth,
                )
            )
        return [
            RunFindingItem(**dict(fr), citations=by_finding.get(fr["finding_id"], []))
            for fr in f_rows
        ]


async def _roll_approval_revision_after_edit(
    session,
    *,
    tenant_id: UUID,
    run: dict,
    actor_user_id: UUID,
    reason: str,
) -> tuple[str, str, str, UUID | None]:
    """Recompute canonical package, record editor in run history, and roll a new approval revision if awaiting_approval."""
    run_id = run["id"]
    editors_set = {UUID(str(x)) for x in (run.get("substantive_editors_json") or [])}
    editors_set.add(actor_user_id)
    editors_list = sorted(editors_set, key=str)

    pkg, new_digest, new_score, new_tier = await build_canonical_approval_package(
        session,
        tenant_id=tenant_id,
        run_id=run_id,
        evaluation_revision=int(run["evaluation_revision"]),
    )

    new_ar_id: UUID | None = None
    if run["status"] == "awaiting_approval":
        # Lock active pending approval request and supersede it with a fresh revision (Finding #2)
        old_ar = (
            await session.execute(
                text(
                    """
                    SELECT id, expected_checkpoint_id, initiator_user_id, substantive_editor_ids
                    FROM approval_requests
                    WHERE tenant_id = :tid AND run_id = :rid AND status = 'pending'
                    ORDER BY gate_revision DESC
                    LIMIT 1
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "rid": run_id},
            )
        ).mappings().one_or_none()

        if old_ar is not None:
            editors_set.update(UUID(str(x)) for x in (old_ar["substantive_editor_ids"] or []))
            editors_list = sorted(editors_set, key=str)
            new_gate_rev = int(run["gate_revision"]) + 1
            new_ar_id = new_uuid7()

            await session.execute(
                text(
                    """
                    UPDATE approval_requests
                    SET status = 'invalidated',
                        invalidated_reason = :reason,
                        superseded_by_request_id = :new_aid,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :old_aid AND status = 'pending'
                    """
                ),
                {"tid": tenant_id, "old_aid": old_ar["id"], "new_aid": new_ar_id, "reason": reason},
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
                    "rid": run_id,
                    "grev": new_gate_rev,
                    "digest": new_digest,
                    "cpid": old_ar["expected_checkpoint_id"],
                    "init_by": old_ar["initiator_user_id"],
                    "editors": editors_list,
                    "summary": json.dumps(
                        {
                            "overall_score": str(new_score),
                            "risk_tier": new_tier,
                            "finding_count": len(pkg["findings"]),
                            "consistency_warning_count": len(pkg["consistency_warnings"]),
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
                    "rid": run_id,
                    "grev": new_gate_rev,
                    "new_aid": new_ar_id,
                    "sc": new_score,
                    "rt": new_tier,
                    "ed_json": json.dumps([str(x) for x in editors_list]),
                },
            )
            return str(new_score), new_tier, new_digest.hex(), new_ar_id

    # Pre-gate edit (status == 'running'): persist editor on audit_runs so gate inherits SoD history (Finding #19!)
    await session.execute(
        text(
            """
            UPDATE audit_runs
            SET overall_score = :sc,
                risk_tier = :rt,
                substantive_editors_json = CAST(:ed_json AS jsonb),
                updated_at = clock_timestamp()
            WHERE tenant_id = :tid AND id = :rid
            """
        ),
        {
            "tid": tenant_id,
            "rid": run_id,
            "sc": new_score,
            "rt": new_tier,
            "ed_json": json.dumps([str(x) for x in editors_list]),
        },
    )
    return str(new_score), new_tier, new_digest.hex(), None


async def override_finding(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID,
    finding_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: FindingOverrideRequest,
    request_id: str | None,
) -> dict:
    """Record human finding override serialized on audit_runs lock, rolling a new approval revision if awaiting_approval."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        # Finding #2: Lock audit_runs FOR UPDATE (same lock as approval decision) and forbid edits while resuming/completed!
        run = await _assert_run_access(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            for_update=True,
        )
        if run["status"] not in ("running", "awaiting_approval") or bool(run["cancel_requested"]):
            raise HTTPException(
                status_code=409,
                detail=f"Audit run in status '{run['status']}' is locked and cannot be edited",
            )

        # Finding #12: General override CANNOT bypass unresolved OCR visual review to set pass/fail!
        f_meta = (
            await session.execute(
                text(
                    """
                    SELECT ce.citation_verification_status, af.visual_review_confirmed_by
                    FROM audit_findings af
                    JOIN checklist_evaluations ce
                      ON ce.tenant_id = af.tenant_id AND ce.id = af.evaluation_id
                    WHERE af.tenant_id = :tid AND af.run_id = :rid AND af.id = :fid
                    """
                ),
                {"tid": tenant_id, "rid": run_id, "fid": finding_id},
            )
        ).mappings().one_or_none()
        if f_meta is None:
            raise HTTPException(status_code=404, detail="Finding not found in run")
        if (
            f_meta["citation_verification_status"] == "needs_visual_review"
            and f_meta["visual_review_confirmed_by"] is None
            and payload.final_verdict in ("pass", "fail")
        ):
            raise HTTPException(
                status_code=409,
                detail="Finding requires OCR visual crop confirmation via /confirm-visual-review before setting pass/fail",
            )

        upd = await session.execute(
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
                "rid": run_id,
                "fid": finding_id,
                "fv": payload.final_verdict,
                "fs": payload.final_severity,
                "notes": payload.override_notes,
                "actor": actor_user_id,
            },
        )
        if upd.rowcount == 0:
            raise HTTPException(status_code=404, detail="Finding not found in run")

        score_str, tier, new_digest_hex, new_ar_id = await _roll_approval_revision_after_edit(
            session,
            tenant_id=tenant_id,
            run=run,
            actor_user_id=actor_user_id,
            reason="substantive_finding_override",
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
                    'audit_finding.overridden', 'audit_finding', :fid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "fid": finding_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "run_id": str(run_id),
                        "final_verdict": payload.final_verdict,
                        "final_severity": payload.final_severity,
                        "new_digest_hex": new_digest_hex,
                        "new_approval_id": str(new_ar_id) if new_ar_id else None,
                    }
                ),
            },
        )
        return {
            "finding_id": str(finding_id),
            "overall_score": score_str,
            "risk_tier": tier,
            "new_content_digest_hex": new_digest_hex,
            "new_approval_id": str(new_ar_id) if new_ar_id else None,
        }


async def confirm_visual_review(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID,
    finding_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: VisualReviewConfirmRequest,
    request_id: str | None,
) -> dict:
    """Confirm OCR needs_visual_review crop against versioned original document & record in package (Finding #12)."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        run = await _assert_run_access(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            for_update=True,
        )
        if run["status"] not in ("running", "awaiting_approval") or bool(run["cancel_requested"]):
            raise HTTPException(
                status_code=409,
                detail=f"Audit run in status '{run['status']}' cannot accept visual review confirmations",
            )

        # Finding #12: Validate that submitted document_version_id & page match an actual OCR citation on this finding!
        ocr_cits = (
            await session.execute(
                text(
                    """
                    SELECT document_version_id, anchor_json
                    FROM evidence_citations
                    WHERE tenant_id = :tid AND finding_id = :fid AND citation_kind = 'ocr_region'
                    """
                ),
                {"tid": tenant_id, "fid": finding_id},
            )
        ).mappings().all()
        if ocr_cits:
            matched_ocr = any(
                c["document_version_id"] == payload.document_version_id
                and int((c["anchor_json"] or {}).get("page") or payload.page) == payload.page
                for c in ocr_cits
            )
            if not matched_ocr:
                raise HTTPException(
                    status_code=422,
                    detail="Visual review confirmation crop does not match this finding's versioned OCR evidence",
                )

        crop_ref = {
            "document_version_id": str(payload.document_version_id),
            "page": payload.page,
            "bbox": payload.bbox,
            "notes": payload.notes,
        }
        upd = await session.execute(
            text(
                """
                UPDATE audit_findings
                SET final_verdict = :fv,
                    final_severity = :fs,
                    is_human_overridden = true,
                    override_notes = :notes,
                    overridden_by = :actor,
                    visual_review_confirmed_by = :actor,
                    visual_review_confirmed_at = clock_timestamp(),
                    visual_review_crop_ref = CAST(:crop AS jsonb),
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND run_id = :rid AND id = :fid
                """
            ),
            {
                "tid": tenant_id,
                "rid": run_id,
                "fid": finding_id,
                "fv": payload.confirmed_verdict,
                "fs": payload.confirmed_severity,
                "notes": payload.notes,
                "actor": actor_user_id,
                "crop": json.dumps(crop_ref),
            },
        )
        if upd.rowcount == 0:
            raise HTTPException(status_code=404, detail="Finding not found in run")

        score_str, tier, new_digest_hex, new_ar_id = await _roll_approval_revision_after_edit(
            session,
            tenant_id=tenant_id,
            run=run,
            actor_user_id=actor_user_id,
            reason="ocr_visual_review_confirmed",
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
                    'audit_finding.visual_review_confirmed', 'audit_finding', :fid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "fid": finding_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "run_id": str(run_id),
                        "crop_ref": crop_ref,
                        "confirmed_verdict": payload.confirmed_verdict,
                        "new_digest_hex": new_digest_hex,
                        "new_approval_id": str(new_ar_id) if new_ar_id else None,
                    }
                ),
            },
        )
        return {
            "finding_id": str(finding_id),
            "overall_score": score_str,
            "risk_tier": tier,
            "new_content_digest_hex": new_digest_hex,
            "new_approval_id": str(new_ar_id) if new_ar_id else None,
        }


async def submit_missing_evidence_attestation(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: MissingEvidenceAttestationRequest,
    request_id: str | None,
) -> MissingEvidenceAttestationResponse:
    """Immutable formal auditor attestation over frozen manifest & complete ingestion/OCR coverage (Finding #11)."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        run = await _assert_run_access(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            for_update=True,
        )
        if run["status"] in TERMINAL_RUN_STATUSES or run["status"] == "resuming":
            raise HTTPException(
                status_code=409,
                detail=f"Cannot submit attestation for audit run in status '{run['status']}'",
            )

        manifest = dict(run["frozen_manifest_json"] or {})
        items = list(manifest.get("checklist_items") or [])
        target_item = next((c for c in items if str(c.get("id")) == str(payload.checklist_item_id)), None)
        if target_item is None:
            raise HTTPException(
                status_code=404,
                detail="Checklist item is not part of this run's frozen manifest",
            )

        docs = list(manifest.get("documents") or [])
        if not docs and not payload.confirm_empty_manifest:
            raise HTTPException(
                status_code=409,
                detail="Frozen manifest has zero attached documents; explicit confirm_empty_manifest=true required",
            )
        incomplete = [d for d in docs if d.get("parse_status") != "complete"]
        if incomplete:
            raise HTTPException(
                status_code=409,
                detail="Cannot attest missing evidence while attached documents have incomplete/failed ingestion coverage",
            )

        manifest_hash_hex = str(manifest.get("manifest_sha256_hex") or "").strip()
        if len(manifest_hash_hex) != 64:
            raise HTTPException(status_code=409, detail="Frozen manifest lacks valid SHA-256 hash")
        manifest_hash = bytes.fromhex(manifest_hash_hex)

        required_doc_types = list(target_item.get("required_doc_types") or [])
        pages_total = sum(int(d.get("page_count") or 0) for d in docs)
        search_review = (payload.search_review_summary or payload.notes).strip()
        coverage_summary = {
            "total_documents": len(docs),
            "complete_documents": len(docs),
            "pages_covered": pages_total,
            "required_doc_types": required_doc_types,
            "empty_manifest_confirmed": (len(docs) == 0 and payload.confirm_empty_manifest),
            "non_exhaustive_disclaimer": "Top-K and vector retrieval do not constitute exhaustive natural-language proof; attested by authorized auditor.",
        }
        att_id = new_uuid7()
        try:
            # Finding #11: Strictly immutable INSERT (no ON CONFLICT DO UPDATE silently replacing attester/notes!)
            row = (
                await session.execute(
                    text(
                        """
                        INSERT INTO missing_evidence_attestations (
                            tenant_id, id, run_id, evaluation_revision, checklist_item_id,
                            manifest_hash, rule_version, required_doc_types,
                            coverage_summary_json, search_review_summary, attested_by, notes
                        )
                        VALUES (
                            :tid, :id, :rid, :erev, :cid,
                            :mhash, :rver, CAST(:req_types AS text[]),
                            CAST(:cov AS jsonb), :srev, :actor, :notes
                        )
                        RETURNING id, run_id, evaluation_revision, checklist_item_id, manifest_hash,
                                  rule_version, required_doc_types, coverage_summary_json,
                                  search_review_summary, attested_by, attested_at, notes
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "id": att_id,
                        "rid": run_id,
                        "erev": int(run["evaluation_revision"]),
                        "cid": payload.checklist_item_id,
                        "mhash": manifest_hash,
                        "rver": str(target_item.get("rule_version") or run["rules_version"]),
                        "req_types": required_doc_types,
                        "cov": json.dumps(coverage_summary),
                        "srev": search_review,
                        "actor": actor_user_id,
                        "notes": payload.notes,
                    },
                )
            ).mappings().one()
        except IntegrityError:
            raise HTTPException(
                status_code=409,
                detail="Immutable missing-evidence attestation already exists for this run and checklist item",
            ) from None

        await session.execute(
            text(
                """
                UPDATE checklist_evaluations
                SET evidence_coverage_status = 'coverage_attested', updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND run_id = :rid AND checklist_item_id = :cid
                """
            ),
            {"tid": tenant_id, "rid": run_id, "cid": payload.checklist_item_id},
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
                    'audit_run.missing_evidence_attested', 'missing_evidence_attestation', :aid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "aid": row["id"],
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "run_id": str(run_id),
                        "checklist_item_id": str(payload.checklist_item_id),
                        "manifest_hash_hex": manifest_hash_hex,
                        "required_doc_types": required_doc_types,
                    }
                ),
            },
        )
        return MissingEvidenceAttestationResponse(
            id=row["id"],
            run_id=row["run_id"],
            checklist_item_id=row["checklist_item_id"],
            evaluation_revision=int(row["evaluation_revision"]),
            manifest_hash_hex=bytes(row["manifest_hash"]).hex(),
            rule_version=str(row["rule_version"]),
            required_doc_types=list(row["required_doc_types"] or []),
            coverage_summary=dict(row["coverage_summary_json"] or {}),
            search_review_summary=str(row["search_review_summary"] or ""),
            attested_by=row["attested_by"],
            attested_at=row["attested_at"],
            notes=str(row["notes"]),
        )


async def cancel_audit_run(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> dict:
    """Serialize cancellation with approval decisions, invalidate pending gates, and cancel active jobs (Finding #16)."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        run = await _assert_run_access(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            for_update=True,
        )
        if run["status"] in TERMINAL_RUN_STATUSES:
            return {"run_id": str(run_id), "status": run["status"], "already_terminal": True}

        new_status = "cancelled" if run["status"] in ("queued", "awaiting_approval") else run["status"]
        await session.execute(
            text(
                """
                UPDATE audit_runs
                SET cancel_requested = true,
                    status = :st,
                    completed_at = CASE WHEN :st = 'cancelled' THEN clock_timestamp() ELSE completed_at END,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND id = :rid
                """
            ),
            {"tid": tenant_id, "rid": run_id, "st": new_status},
        )
        # Invalidate any preparing/pending approval gates so no decision can undo cancellation
        await session.execute(
            text(
                """
                UPDATE approval_requests
                SET status = 'invalidated',
                    invalidated_reason = 'run_cancelled',
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND run_id = :rid AND status IN ('preparing', 'pending')
                """
            ),
            {"tid": tenant_id, "rid": run_id},
        )
        # Cancel queued/pending_admission background jobs & steps for this run
        await session.execute(
            text(
                """
                UPDATE job_steps js
                SET status = 'cancelled', lease_until = NULL, updated_at = clock_timestamp()
                FROM background_jobs bj
                WHERE bj.tenant_id = js.tenant_id
                  AND bj.id = js.job_id
                  AND bj.tenant_id = :tid
                  AND bj.resource_id = :rid
                  AND js.status IN ('queued', 'retryable')
                """
            ),
            {"tid": tenant_id, "rid": run_id},
        )
        await session.execute(
            text(
                """
                UPDATE background_jobs
                SET status = CASE WHEN status IN ('pending_admission', 'queued') THEN 'cancelled' ELSE status END,
                    cancel_requested = true,
                    stage = CASE WHEN status IN ('pending_admission', 'queued') THEN 'cancelled' ELSE stage END,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid
                  AND resource_id = :rid
                  AND status IN ('pending_admission', 'queued', 'running')
                """
            ),
            {"tid": tenant_id, "rid": run_id},
        )
        await append_run_stream_event(
            session,
            tenant_id=tenant_id,
            run_id=run_id,
            event_type="run_snapshot",
            payload={"status": new_status, "cancel_requested": True},
        )
        return {"run_id": str(run_id), "status": new_status, "already_terminal": False}


def _sse_frame(event: str, data: dict, event_id: int | None = None) -> str:
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


async def stream_durable_run_events(
    app_session_factory,
    *,
    redis_url: str,
    tenant_id: UUID,
    run_id: UUID,
    last_event_id: str | None = None,
    reauthorize_fn: Callable[[], Awaitable[bool]] | None = None,
    poll_seconds: float = 2.0,
    max_duration_seconds: float = 840.0,
) -> AsyncIterator[str]:
    """Durable ordered SSE stream backed by `run_stream_events` + Last-Event-ID + watermark drain (Finding #22)."""
    started = time.monotonic()
    cursor = 0
    if last_event_id is not None and last_event_id.strip():
        try:
            cursor = int(last_event_id.strip())
            if cursor < 0:
                raise ValueError
        except ValueError:
            yield _sse_frame("resync_required", {"reason": "invalid_cursor"})
            return

        async with tenant_transaction(app_session_factory, tenant_id) as session:
            bounds = (
                await session.execute(
                    text(
                        """
                        SELECT MIN(seq) AS min_seq, MAX(seq) AS max_seq
                        FROM run_stream_events
                        WHERE tenant_id = :tid AND run_id = :rid
                        """
                    ),
                    {"tid": tenant_id, "rid": run_id},
                )
            ).mappings().one()
            min_s, max_s = bounds["min_seq"], bounds["max_seq"]
            if min_s is not None and (cursor < int(min_s) - 1 or (max_s is not None and cursor > int(max_s))):
                yield _sse_frame("resync_required", {"reason": "cursor_expired", "snapshot_seq": int(max_s or 0)})
                return

    channel = run_channel_name(tenant_id, run_id)
    redis_client = aioredis.from_url(redis_url, socket_connect_timeout=2.0, socket_timeout=3.0)
    pubsub = redis_client.pubsub()
    subscribed = False
    try:
        with contextlib.suppress(Exception):
            await pubsub.subscribe(channel)
            subscribed = True

        last_keepalive = time.monotonic()
        while (time.monotonic() - started) < max_duration_seconds:
            if reauthorize_fn is not None and not await reauthorize_fn():
                yield _sse_frame("error", {"code": "AUTHZ_REVOKED", "detail": "Authorization revoked or expired"})
                return

            async with tenant_transaction(app_session_factory, tenant_id) as session:
                run_meta = (
                    await session.execute(
                        text("SELECT status, last_event_seq FROM audit_runs WHERE tenant_id = :tid AND id = :rid"),
                        {"tid": tenant_id, "rid": run_id},
                    )
                ).mappings().one_or_none()
                if run_meta is None:
                    return
                run_status = str(run_meta["status"])
                watermark = int(run_meta["last_event_seq"] or 0)

                events = (
                    await session.execute(
                        text(
                            """
                            SELECT seq, event_type, payload_json
                            FROM run_stream_events
                            WHERE tenant_id = :tid AND run_id = :rid AND seq > :cur
                            ORDER BY seq ASC
                            LIMIT 100
                            """
                        ),
                        {"tid": tenant_id, "rid": run_id, "cur": cursor},
                    )
                ).mappings().all()

            for ev in events:
                cursor = int(ev["seq"])
                yield _sse_frame(str(ev["event_type"]), dict(ev["payload_json"] or {}), event_id=cursor)

            # Finding #22: When terminal or awaiting_approval, drain ALL pages up to captured watermark before closing!
            if run_status in TERMINAL_RUN_STATUSES or run_status == "awaiting_approval":
                if cursor >= watermark or not events:
                    return
                continue

            if events and len(events) == 100:
                continue

            if subscribed:
                with contextlib.suppress(Exception):
                    await pubsub.get_message(ignore_subscribe_messages=True, timeout=poll_seconds)
            else:
                await asyncio.sleep(poll_seconds)

            if (time.monotonic() - last_keepalive) >= 20.0:
                last_keepalive = time.monotonic()
                yield ": keepalive\n\n"
    finally:
        with contextlib.suppress(Exception):
            if subscribed:
                await pubsub.unsubscribe(channel)
            await pubsub.aclose()
        await redis_client.aclose()
