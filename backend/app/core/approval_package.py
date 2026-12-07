"""Canonical immutable approval package builder & SHA-256 digest (ADR-007, ADR-010).

Shared by `audits`, `approvals`, and `worker` without violating vertical module independence.
Covers every substantive field so no finding, note, citation, visual-review confirmation,
attestation, consistency warning, or score input can change without changing `content_digest_sha256`.
"""

from __future__ import annotations

import hashlib
import json
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import text

from app.core.certificate_conflicts import warning_messages

_VERDICT_FACTORS = {
    "pass": Decimal("1.0"),
    "partial": Decimal("0.5"),
    "needs_review": Decimal("0.5"),
    "fail": Decimal("0.0"),
}


def compute_score_from_findings(findings: list[dict]) -> tuple[Decimal, str, dict]:
    """Deterministic Python weighted compliance score (identical to audits.scoring)."""
    if not findings:
        return (
            Decimal("0.00"),
            "high",
            {"rules_version": "rules-v1", "total_items": 0, "rule": "empty_checklist_defaults_high"},
        )
    total_weight = Decimal(0)
    earned_weight = Decimal(0)
    critical_fails = 0
    major_fails = 0
    needs_review_count = 0

    for f in findings:
        w = max(Decimal("0.01"), Decimal(str(f.get("weight") or "10.00")))
        v = str(f.get("final_verdict") or "needs_review")
        sev = str(f.get("final_severity") or "major")
        total_weight += w
        earned_weight += w * _VERDICT_FACTORS.get(v, Decimal("0.5"))
        if v == "fail" and sev == "critical":
            critical_fails += 1
        elif v == "fail" and sev == "major":
            major_fails += 1
        elif v == "needs_review":
            needs_review_count += 1

    raw = (earned_weight / total_weight) * Decimal(100)
    score = raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if critical_fails > 0 or score < Decimal("50.00"):
        tier = "critical"
    elif major_fails >= 2 or score < Decimal("70.00"):
        tier = "high"
    elif major_fails == 1 or needs_review_count > 0 or score < Decimal("85.00"):
        tier = "medium"
    else:
        tier = "low"

    return (
        score,
        tier,
        {
            "rules_version": "rules-v1",
            "total_items": len(findings),
            "critical_fails": critical_fails,
            "major_fails": major_fails,
            "needs_review_count": needs_review_count,
            "weighted_score": str(score),
        },
    )


async def build_canonical_approval_package(
    session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    evaluation_revision: int | None = None,
) -> tuple[dict, bytes, Decimal, str]:
    """Build the immutable frozen approval package snapshot and its SHA-256 content digest.

    Includes:
    - All findings (verdicts, severities, titles, summaries, human override notes, visual confirmations,
      missing-evidence attestation references, weight inputs)
    - All authorized citations (redacting any document revoked from the project!)
    - Cross-document consistency warnings
    - Deterministic risk score & breakdown
    - Draft executive summary
    """
    run_row = (
        await session.execute(
            text(
                """
                SELECT r.project_id, r.evaluation_revision, r.consistency_warnings_json,
                       r.frozen_manifest_json, r.rules_version
                FROM audit_runs r
                WHERE r.tenant_id = :tid AND r.id = :rid
                """
            ),
            {"tid": tenant_id, "rid": run_id},
        )
    ).mappings().one()

    eval_rev = evaluation_revision if evaluation_revision is not None else int(run_row["evaluation_revision"])
    project_id = run_row["project_id"]

    f_rows = (
        await session.execute(
            text(
                """
                SELECT af.id AS finding_id, af.checklist_item_id, af.evaluation_id,
                       pci.item_code, pci.title AS item_title, pci.weight,
                       af.ai_verdict, af.final_verdict, af.ai_severity, af.final_severity,
                       ce.retrieval_status, ce.citation_verification_status, ce.evidence_coverage_status,
                       af.title, af.summary, af.is_human_overridden, af.override_notes, af.overridden_by,
                       af.attestation_id, af.visual_review_confirmed_by, af.visual_review_confirmed_at,
                       af.visual_review_crop_ref
                FROM audit_findings af
                JOIN project_checklist_items pci
                  ON pci.tenant_id = af.tenant_id AND pci.id = af.checklist_item_id
                JOIN checklist_evaluations ce
                  ON ce.tenant_id = af.tenant_id AND ce.id = af.evaluation_id
                WHERE af.tenant_id = :tid
                  AND af.run_id = :rid
                  AND ce.evaluation_revision = :erev
                ORDER BY pci.ordinal ASC, af.id ASC
                """
            ),
            {"tid": tenant_id, "rid": run_id, "erev": eval_rev},
        )
    ).mappings().all()

    c_rows = (
        await session.execute(
            text(
                """
                SELECT ec.id AS citation_id, ec.finding_id,
                       dv.document_id, ec.document_version_id, dv.original_filename,
                       ec.parse_id, ec.chunk_id, ec.citation_kind,
                       ec.server_excerpt, ec.verification_status,
                       ec.anchor_json, ec.verification_detail_json,
                       CASE WHEN pdv.status = 'active' AND d.deleted_at IS NULL THEN true ELSE false END AS is_authorized
                FROM evidence_citations ec
                JOIN audit_findings af ON af.tenant_id = ec.tenant_id AND af.id = ec.finding_id
                JOIN checklist_evaluations ce ON ce.tenant_id = af.tenant_id AND ce.id = af.evaluation_id
                JOIN document_versions dv ON dv.tenant_id = ec.tenant_id AND dv.id = ec.document_version_id
                JOIN documents d ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                LEFT JOIN project_document_versions pdv
                  ON pdv.tenant_id = ec.tenant_id
                 AND pdv.project_id = :pid
                 AND pdv.document_version_id = ec.document_version_id
                WHERE ec.tenant_id = :tid
                  AND af.run_id = :rid
                  AND ce.evaluation_revision = :erev
                ORDER BY ec.finding_id ASC, ec.id ASC
                """
            ),
            {"tid": tenant_id, "rid": run_id, "pid": project_id, "erev": eval_rev},
        )
    ).mappings().all()

    cits_by_finding: dict[str, list[dict]] = {}
    for cr in c_rows:
        is_auth = bool(cr["is_authorized"])
        cits_by_finding.setdefault(str(cr["finding_id"]), []).append(
            {
                "citation_id": str(cr["citation_id"]),
                "document_id": str(cr["document_id"]),
                "document_version_id": str(cr["document_version_id"]),
                "original_filename": str(cr["original_filename"]) if is_auth else "[REDACTED: document revoked]",
                "parse_id": str(cr["parse_id"]),
                "chunk_id": str(cr["chunk_id"]),
                "citation_kind": str(cr["citation_kind"]),
                "server_excerpt": str(cr["server_excerpt"]) if is_auth else "",
                "verification_status": str(cr["verification_status"]),
                "anchor_json": dict(cr["anchor_json"] or {}) if is_auth else {"redacted": True},
                "verification_detail": dict(cr["verification_detail_json"] or {}),
                "redacted": not is_auth,
            }
        )

    findings_list: list[dict] = []
    visual_confirmations: list[dict] = []
    for fr in f_rows:
        fid_str = str(fr["finding_id"])
        vc_by = str(fr["visual_review_confirmed_by"]) if fr["visual_review_confirmed_by"] else None
        vc_at = fr["visual_review_confirmed_at"].isoformat() if fr["visual_review_confirmed_at"] else None
        vc_crop = dict(fr["visual_review_crop_ref"] or {}) if fr["visual_review_crop_ref"] else None
        if vc_by:
            visual_confirmations.append(
                {
                    "finding_id": fid_str,
                    "confirmed_by": vc_by,
                    "confirmed_at": vc_at,
                    "crop_ref": vc_crop,
                }
            )
        findings_list.append(
            {
                "finding_id": fid_str,
                "checklist_item_id": str(fr["checklist_item_id"]),
                "item_code": str(fr["item_code"]),
                "item_title": str(fr["item_title"]),
                "weight": str(fr["weight"] or "10.00"),
                "ai_verdict": str(fr["ai_verdict"]),
                "final_verdict": str(fr["final_verdict"]),
                "ai_severity": str(fr["ai_severity"]),
                "final_severity": str(fr["final_severity"]),
                "retrieval_status": fr["retrieval_status"],
                "citation_verification_status": fr["citation_verification_status"],
                "evidence_coverage_status": fr["evidence_coverage_status"],
                "title": str(fr["title"]),
                "summary": str(fr["summary"]),
                "is_human_overridden": bool(fr["is_human_overridden"]),
                "override_notes": fr["override_notes"],
                "overridden_by": str(fr["overridden_by"]) if fr["overridden_by"] else None,
                "attestation_id": str(fr["attestation_id"]) if fr["attestation_id"] else None,
                "visual_review_confirmed_by": vc_by,
                "visual_review_confirmed_at": vc_at,
                "visual_review_crop_ref": vc_crop,
                "citations": cits_by_finding.get(fid_str, []),
            }
        )

    score, risk_tier, breakdown = compute_score_from_findings(findings_list)
    consistency_warnings = warning_messages(run_row["consistency_warnings_json"] or [])
    manifest = dict(run_row["frozen_manifest_json"] or {})

    package = {
        "package_schema_version": "2.0",
        "tenant_id": str(tenant_id),
        "run_id": str(run_id),
        "evaluation_revision": eval_rev,
        "rules_version": str(run_row["rules_version"] or "rules-v1"),
        "manifest_sha256_hex": manifest.get("manifest_sha256_hex"),
        "overall_score": str(score),
        "risk_tier": risk_tier,
        "score_breakdown": breakdown,
        "consistency_warnings": consistency_warnings,
        "visual_confirmations": visual_confirmations,
        "findings": findings_list,
        "draft_summary": (
            f"Evaluation rev {eval_rev}: {len(findings_list)} checklist item(s), "
            f"score {score}/100 ({risk_tier}), {len(consistency_warnings)} cross-document warning(s)."
        ),
    }
    canonical_bytes = json.dumps(package, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    digest_bytes = hashlib.sha256(canonical_bytes).digest()
    return package, digest_bytes, score, risk_tier
