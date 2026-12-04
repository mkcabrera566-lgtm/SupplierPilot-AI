"""Anti-hallucination deterministic citation verifier & 4D status engine (ADR-006).

Iron Rules:
1. Model selects evidence anchor IDs (`E1`, `E2`...); SERVER generates authoritative `server_excerpt`
   directly from immutable `document_chunks` snapshots (never trusts model hand-written quotes).
2. Zero 0.85 fuzzy matching pass: exact verification on dates (`2026-11-30` != `2026-11-03`),
   numbers/units, token-bounded identifiers (`ISO-900` != `ISO-9001`), table cells against structured
   provenance, and negation polarity (`不得`/`not` vs `可以`/`allowed`).
3. Every cited `evidence_id` MUST belong to the exact serialized context map sent to the model.
4. Empty claims, ungrounded semantic claims (zero lexical overlap with cited span), or absence
   conclusions disguised with unrelated citations cannot pass verification.
5. OCR chunks triggering `needs_visual_review` ALWAYS keep `business_verdict = 'needs_review'`
   until an authorized reviewer visually confirms the versioned original crop.
6. Zero false missing-evidence `fail`: formal missing-evidence `fail` requires complete retrieval,
   rule permission, AND an immutable attestation bound to the run, emitting an explicit
   `missing_evidence_attestation` citation record.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

RetrievalStatus = Literal["complete", "degraded", "failed"]
CitationVerificationStatus = Literal["verified", "rejected", "needs_visual_review"]
EvidenceCoverageStatus = Literal["coverage_incomplete", "coverage_attested"]
BusinessVerdict = Literal["pass", "fail", "partial", "needs_review"]

_DATE_RE = re.compile(r"\b(20\d{2}|19\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])\b")
_CN_DATE_RE = re.compile(r"(20\d{2}|19\d{2})年(0?[1-9]|1[0-2])月(0?[1-9]|[12]\d|3[01])日")
_NUMBER_RE = re.compile(
    r"\b\d+(?:\.\d+)?(?:\s*(?:%|ppm|mg/kg|kg|g|days|months|years|天|月|年|元|USD|CNY))?\b",
    re.IGNORECASE,
)
_IDENTIFIER_RE = re.compile(
    r"(?<![A-Z0-9])(?:(?:ISO|IEC|GB/T|IATF|AS|CERT|SOP|LOT|PO|CNAS|CMA)[-_ ]?[A-Z0-9][A-Z0-9.:/-]{2,24})(?![A-Z0-9])",
    re.IGNORECASE,
)
_NEGATION_TOKENS = (
    "不得",
    "禁止",
    "不可",
    "严禁",
    "未通过",
    "不合格",
    "过期",
    "吊销",
    "失效",
    "not ",
    "never",
    "prohibited",
    "forbidden",
    "expired",
    "non-compliant",
    "revoked",
    "failed",
)
_ABSENCE_MARKERS = (
    "missing evidence",
    "no evidence",
    "not provided",
    "no supporting document",
    "absent from",
    "not found in",
    "failed to provide",
    "缺失证据",
    "未提供",
    "缺少证明",
    "无相关证明",
    "未找到证据",
    "缺少证据",
)
_OCR_AMBIGUOUS_ZERO_O_RE = re.compile(r"\b[A-Z0-9]*[0O][0-9]+[A-Z0-9]*\b")
_OCR_VISUAL_CONFIDENCE_THRESHOLD = 0.85
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "have", "has", "been", "being", "into", "onto", "upon", "about", "above",
        "under", "over", "evidence", "document", "supplier", "audit", "item", "shows",
    }
)


@dataclass(frozen=True)
class AuthorizedEvidenceAnchor:
    evidence_id: str
    document_version_id: UUID
    parse_id: UUID
    chunk_id: UUID
    document_sha256: bytes
    content: str
    provenance: dict
    source_type: str = "native_text"
    ocr_confidence: float | None = None


@dataclass(frozen=True)
class VerifiedCitationRecord:
    evidence_id: str | None
    document_version_id: UUID | None
    parse_id: UUID | None
    chunk_id: UUID | None
    document_sha256: bytes | None
    citation_kind: Literal[
        "verbatim_text",
        "table_cell",
        "ocr_region",
        "paraphrase_inference",
        "missing_evidence_attestation",
    ]
    anchor_json: dict
    server_excerpt: str
    verification_status: CitationVerificationStatus
    verification_detail: dict = field(default_factory=dict)


@dataclass(frozen=True)
class VerificationOutcome:
    retrieval_status: RetrievalStatus
    citation_verification_status: CitationVerificationStatus
    evidence_coverage_status: EvidenceCoverageStatus
    business_verdict: BusinessVerdict
    citations: list[VerifiedCitationRecord]
    rejection_reasons: list[str] = field(default_factory=list)
    attestation_id: UUID | None = None


def _extract_normalized_dates(text: str) -> set[str]:
    out: set[str] = set()
    for m in _DATE_RE.finditer(text):
        out.add(f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}")
    for m in _CN_DATE_RE.finditer(text):
        out.add(f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}")
    return out


def _extract_normalized_numbers(text: str) -> set[str]:
    # Strip dates first so date components (2026, 11, 30) are checked as dates, not detached integers
    stripped = _DATE_RE.sub(" ", _CN_DATE_RE.sub(" ", text))
    return {re.sub(r"\s+", "", m.group(0)).lower() for m in _NUMBER_RE.finditer(stripped)}


def _extract_identifiers(text: str) -> set[str]:
    return {re.sub(r"\s+", " ", m.group(0)).strip().upper() for m in _IDENTIFIER_RE.finditer(text)}


def _identifier_present_bounded(identifier: str, source_upper: str) -> bool:
    norm_id = re.sub(r"\s+", " ", identifier.strip().upper())
    if not norm_id:
        return False
    # Exact token-boundary check: "ISO-900" MUST NOT match "ISO-9001"
    pattern = re.compile(r"(?<![A-Z0-9])" + re.escape(norm_id) + r"(?![A-Z0-9])")
    if pattern.search(source_upper):
        return True
    # Also allow hyphen/space equivalence (ISO 9001 vs ISO-9001) while keeping exact boundaries
    alt = re.escape(norm_id).replace(r"\-", r"[\s-]").replace(r"\ ", r"[\s-]")
    return bool(re.search(r"(?<![A-Z0-9])" + alt + r"(?![A-Z0-9])", source_upper))


def _has_negation(text: str) -> bool:
    low = text.lower()
    return any(tok in low for tok in _NEGATION_TOKENS)


def _asserts_absence(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in _ABSENCE_MARKERS)


def _meaningful_terms(text: str) -> set[str]:
    ascii_t = {
        t.lower()
        for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{2,}", text)
        if t.lower() not in _STOPWORDS
    }
    cjk_t = set(re.findall(r"[\u4e00-\u9fff]{2,}", text))
    return ascii_t | cjk_t


def _cell_ref_matches_provenance(claimed_cell: str, provenance: dict) -> bool:
    target = claimed_cell.strip().upper()
    if not target:
        return False
    prov_cell = str(provenance.get("cell_ref") or "").strip().upper()
    if prov_cell and prov_cell == target:
        return True
    prov_range = str(provenance.get("cell_range") or "").strip().upper()
    if prov_range:
        if target == prov_range:
            return True
        # Check rectangular cell range e.g. "A1:C5"
        m_range = re.match(r"^([A-Z]+)(\d+):([A-Z]+)(\d+)$", prov_range)
        m_cell = re.match(r"^([A-Z]+)(\d+)$", target)
        if m_range and m_cell:
            def _col_num(col: str) -> int:
                n = 0
                for ch in col:
                    n = n * 26 + (ord(ch) - ord("A") + 1)
                return n

            c1, r1, c2, r2 = _col_num(m_range.group(1)), int(m_range.group(2)), _col_num(m_range.group(3)), int(m_range.group(4))
            tc, tr = _col_num(m_cell.group(1)), int(m_cell.group(2))
            if min(c1, c2) <= tc <= max(c1, c2) and min(r1, r2) <= tr <= max(r1, r2):
                return True
    cells_list = provenance.get("cell_refs") or provenance.get("cells") or []
    return bool(isinstance(cells_list, list) and any(str(c).strip().upper() == target for c in cells_list))


def verify_model_evaluation(
    *,
    proposed_verdict: str,
    claims: list[dict],
    allowed_context: dict[str, AuthorizedEvidenceAnchor],
    retrieval_status: RetrievalStatus,
    has_missing_evidence_attestation: bool = False,
    allow_missing_evidence_fail: bool = False,
    is_missing_evidence_claim: bool = False,
    summary_text: str = "",
    rationale_text: str = "",
    attestation_id: UUID | None = None,
    attestation_meta: dict | None = None,
) -> VerificationOutcome:
    """Deterministically verify model claims & compute 4 orthogonal ADR-006 statuses."""
    valid_verdicts = {"pass", "fail", "partial", "needs_review"}
    verdict: BusinessVerdict = (
        proposed_verdict if proposed_verdict in valid_verdicts else "needs_review"  # type: ignore[assignment]
    )
    coverage_status: EvidenceCoverageStatus = (
        "coverage_attested" if has_missing_evidence_attestation else "coverage_incomplete"
    )
    citations: list[VerifiedCitationRecord] = []
    rejection_reasons: list[str] = []

    # Finding #10: Classify absence by asserted obligation (not merely empty claims array!)
    claims_assert_absence = any(_asserts_absence(str(c.get("claim_text") or "")) for c in claims)
    narrative_asserts_absence = _asserts_absence(f"{summary_text} {rationale_text}")
    effective_missing_claim = is_missing_evidence_claim or claims_assert_absence or narrative_asserts_absence

    # 1. Missing-evidence fail contract (ADR-006 P0 + Finding #11):
    # Never allow missing-evidence fail unless retrieval is complete AND an immutable attestation exists!
    if effective_missing_claim or not claims:
        if (
            verdict == "fail"
            and effective_missing_claim
            and retrieval_status == "complete"
            and allow_missing_evidence_fail
            and has_missing_evidence_attestation
            and attestation_id is not None
        ):
            meta = dict(attestation_meta or {})
            att_excerpt = (
                f"Formal Missing-Evidence Attestation ({attestation_id}): "
                f"{meta.get('search_review_summary') or meta.get('notes') or 'Verified absent over frozen manifest.'}"
            )[:600]
            att_citation = VerifiedCitationRecord(
                evidence_id="ATTESTATION",
                document_version_id=None,
                parse_id=None,
                chunk_id=None,
                document_sha256=None,
                citation_kind="missing_evidence_attestation",
                anchor_json={
                    "locator_kind": "missing_evidence_attestation",
                    "attestation_id": str(attestation_id),
                    "manifest_hash_hex": meta.get("manifest_hash_hex"),
                    "rule_version": meta.get("rule_version"),
                    "required_doc_types": meta.get("required_doc_types") or [],
                },
                server_excerpt=att_excerpt,
                verification_status="verified",
                verification_detail={"verified_by": "deterministic-verifier-v1", "attestation_id": str(attestation_id)},
            )
            return VerificationOutcome(
                retrieval_status=retrieval_status,
                citation_verification_status="verified",
                evidence_coverage_status="coverage_attested",
                business_verdict="fail",
                citations=[att_citation],
                attestation_id=attestation_id,
            )

        if verdict != "needs_review":
            rejection_reasons.append(
                "Unattested missing-evidence or uncited verdict downgraded to needs_review per ADR-006"
            )
        return VerificationOutcome(
            retrieval_status=retrieval_status,
            citation_verification_status="rejected" if (verdict in ("pass", "fail") and not claims) else "needs_visual_review",
            evidence_coverage_status=coverage_status,
            business_verdict="needs_review",
            citations=[],
            rejection_reasons=rejection_reasons,
        )

    any_rejected = False
    any_visual_review = False
    any_paraphrase_inference = False

    for claim in claims:
        eid = str(claim.get("evidence_id") or "").strip()
        claim_text = str(claim.get("claim_text") or "").strip()
        req_kind = str(claim.get("citation_kind") or "verbatim_text")

        # Rule A: Context boundary check (no hallucinated or out-of-context E-IDs)
        anchor = allowed_context.get(eid)
        if anchor is None:
            any_rejected = True
            rejection_reasons.append(f"Hallucinated or unauthorized evidence_id '{eid}' not in serialized model context")
            continue

        # Rule B: Authoritative excerpt generated by SERVER from immutable chunk snapshot
        server_excerpt = " ".join(anchor.content.split())[:600]

        # Finding #10: Reject empty / trivial claim_text!
        if len(re.sub(r"\s+", "", claim_text)) < 5:
            any_rejected = True
            rejection_reasons.append(f"Empty or trivial claim_text rejected on {eid}")
            citations.append(
                VerifiedCitationRecord(
                    evidence_id=eid,
                    document_version_id=anchor.document_version_id,
                    parse_id=anchor.parse_id,
                    chunk_id=anchor.chunk_id,
                    document_sha256=anchor.document_sha256,
                    citation_kind="verbatim_text",
                    anchor_json=anchor.provenance,
                    server_excerpt=server_excerpt,
                    verification_status="rejected",
                    verification_detail={"reason": "empty_claim_text"},
                )
            )
            continue

        src_dates = _extract_normalized_dates(anchor.content)
        src_nums = _extract_normalized_numbers(anchor.content)
        src_upper = anchor.content.upper()
        src_neg = _has_negation(anchor.content)

        # Independently extract dates from claim_text AND optional referenced_dates
        claim_dates = _extract_normalized_dates(claim_text)
        for d in claim.get("referenced_dates") or []:
            claim_dates.update(_extract_normalized_dates(str(d)))

        mismatched_dates = [d for d in claim_dates if d not in src_dates]
        if mismatched_dates:
            any_rejected = True
            rejection_reasons.append(
                f"Date mismatch on {eid}: claimed {mismatched_dates} not present verbatim in source {sorted(src_dates)}"
            )
            citations.append(
                VerifiedCitationRecord(
                    evidence_id=eid,
                    document_version_id=anchor.document_version_id,
                    parse_id=anchor.parse_id,
                    chunk_id=anchor.chunk_id,
                    document_sha256=anchor.document_sha256,
                    citation_kind="verbatim_text",
                    anchor_json=anchor.provenance,
                    server_excerpt=server_excerpt,
                    verification_status="rejected",
                    verification_detail={"reason": "date_mismatch", "claimed": mismatched_dates, "source": sorted(src_dates)},
                )
            )
            continue

        # Independently extract identifiers from claim_text AND optional referenced_identifiers (token-bounded!)
        claimed_ids = _extract_identifiers(claim_text)
        for i in claim.get("referenced_identifiers") or []:
            val = str(i).strip().upper()
            if val:
                claimed_ids.add(val)
        mismatched_ids = sorted(cid for cid in claimed_ids if not _identifier_present_bounded(cid, src_upper))
        if mismatched_ids:
            any_rejected = True
            rejection_reasons.append(f"Identifier mismatch on {eid}: {mismatched_ids} absent (token-bounded) in source")
            citations.append(
                VerifiedCitationRecord(
                    evidence_id=eid,
                    document_version_id=anchor.document_version_id,
                    parse_id=anchor.parse_id,
                    chunk_id=anchor.chunk_id,
                    document_sha256=anchor.document_sha256,
                    citation_kind="verbatim_text",
                    anchor_json=anchor.provenance,
                    server_excerpt=server_excerpt,
                    verification_status="rejected",
                    verification_detail={"reason": "identifier_mismatch", "claimed": mismatched_ids},
                )
            )
            continue

        # Independently extract numbers/units from claim_text AND optional referenced_numbers
        claimed_nums = _extract_normalized_numbers(claim_text)
        for n in claim.get("referenced_numbers") or []:
            val = re.sub(r"\s+", "", str(n)).lower()
            if val:
                claimed_nums.add(val)
        mismatched_nums = sorted(n for n in claimed_nums if n not in src_nums)
        if mismatched_nums:
            any_rejected = True
            rejection_reasons.append(f"Numeric/unit mismatch on {eid}: {mismatched_nums} absent in source")
            citations.append(
                VerifiedCitationRecord(
                    evidence_id=eid,
                    document_version_id=anchor.document_version_id,
                    parse_id=anchor.parse_id,
                    chunk_id=anchor.chunk_id,
                    document_sha256=anchor.document_sha256,
                    citation_kind="verbatim_text",
                    anchor_json=anchor.provenance,
                    server_excerpt=server_excerpt,
                    verification_status="rejected",
                    verification_detail={"reason": "numeric_mismatch", "claimed": mismatched_nums},
                )
            )
            continue

        # Negation polarity flip check ("不得" vs "可以" / "not compliant" vs "pass")
        claim_neg = _has_negation(claim_text)
        asserted_pol = str(claim.get("asserted_polarity") or "")
        if (claim_neg != src_neg and (claim_neg or src_neg) and req_kind != "paraphrase_inference") or (
            asserted_pol == "positive" and src_neg and verdict == "pass"
        ):
            any_rejected = True
            rejection_reasons.append(f"Negation polarity flip detected on {eid} between claim and source text")
            citations.append(
                VerifiedCitationRecord(
                    evidence_id=eid,
                    document_version_id=anchor.document_version_id,
                    parse_id=anchor.parse_id,
                    chunk_id=anchor.chunk_id,
                    document_sha256=anchor.document_sha256,
                    citation_kind="verbatim_text",
                    anchor_json=anchor.provenance,
                    server_excerpt=server_excerpt,
                    verification_status="rejected",
                    verification_detail={"reason": "negation_polarity_flip", "source_has_negation": src_neg, "claim_has_negation": claim_neg},
                )
            )
            continue

        # Table cell coordinate verification against structured provenance (Finding #10)
        claimed_cell = claim.get("cell_ref")
        is_excel_prov = anchor.provenance.get("locator_kind") in ("excel_cell", "excel_range") or req_kind == "table_cell"
        if claimed_cell and is_excel_prov and not _cell_ref_matches_provenance(str(claimed_cell), anchor.provenance):
            any_rejected = True
            rejection_reasons.append(f"Table cell reference {claimed_cell} not present in structured provenance for {eid}")
            citations.append(
                VerifiedCitationRecord(
                    evidence_id=eid,
                    document_version_id=anchor.document_version_id,
                    parse_id=anchor.parse_id,
                    chunk_id=anchor.chunk_id,
                    document_sha256=anchor.document_sha256,
                    citation_kind="table_cell",
                    anchor_json=anchor.provenance,
                    server_excerpt=server_excerpt,
                    verification_status="rejected",
                    verification_detail={"reason": "table_cell_mismatch", "claimed_cell": claimed_cell},
                )
            )
            continue

        # Grounding check: claim_text must share meaningful lexical terms with the cited source chunk (Finding #10)
        claim_terms = _meaningful_terms(claim_text)
        src_terms = _meaningful_terms(anchor.content)
        if claim_terms and src_terms and not (claim_terms & src_terms) and req_kind != "paraphrase_inference":
            any_rejected = True
            rejection_reasons.append(f"Unsupported claim on {eid}: zero lexical overlap with cited source span")
            citations.append(
                VerifiedCitationRecord(
                    evidence_id=eid,
                    document_version_id=anchor.document_version_id,
                    parse_id=anchor.parse_id,
                    chunk_id=anchor.chunk_id,
                    document_sha256=anchor.document_sha256,
                    citation_kind="verbatim_text",
                    anchor_json=anchor.provenance,
                    server_excerpt=server_excerpt,
                    verification_status="rejected",
                    verification_detail={"reason": "unsupported_claim_no_source_overlap"},
                )
            )
            continue

        # OCR visual-review escalation (low confidence, key dates/numbers, negation, or 0/O ambiguity)
        is_ocr = anchor.source_type == "ocr" or anchor.provenance.get("source_type") == "ocr"
        ocr_needs_visual = False
        if is_ocr:
            low_conf = anchor.ocr_confidence is None or anchor.ocr_confidence < _OCR_VISUAL_CONFIDENCE_THRESHOLD
            has_ambiguous_zero_o = bool(_OCR_AMBIGUOUS_ZERO_O_RE.search(anchor.content))
            if low_conf or src_dates or src_nums or src_neg or has_ambiguous_zero_o:
                ocr_needs_visual = True
                any_visual_review = True

        # Determine final citation kind & status
        if req_kind == "paraphrase_inference":
            cit_kind = "paraphrase_inference"
            any_paraphrase_inference = True
            cit_status: CitationVerificationStatus = "needs_visual_review" if ocr_needs_visual else "verified"
        elif is_ocr:
            cit_kind = "ocr_region"
            cit_status = "needs_visual_review" if ocr_needs_visual else "verified"
        elif anchor.source_type == "table_cell" or anchor.provenance.get("source_type") == "table_cell":
            cit_kind = "table_cell"
            cit_status = "verified"
        else:
            cit_kind = "verbatim_text"
            cit_status = "verified"

        citations.append(
            VerifiedCitationRecord(
                evidence_id=eid,
                document_version_id=anchor.document_version_id,
                parse_id=anchor.parse_id,
                chunk_id=anchor.chunk_id,
                document_sha256=anchor.document_sha256,
                citation_kind=cit_kind,  # type: ignore[arg-type]
                anchor_json=anchor.provenance,
                server_excerpt=server_excerpt,
                verification_status=cit_status,
                verification_detail={
                    "verified_by": "deterministic-verifier-v1",
                    "ocr_visual_review_triggered": ocr_needs_visual,
                    "paraphrase_inference": cit_kind == "paraphrase_inference",
                },
            )
        )

    # Compute final orthogonal statuses (ADR-006 hard rules + Finding #12)
    if any_rejected:
        final_cit_status: CitationVerificationStatus = "rejected"
        final_verdict: BusinessVerdict = "needs_review"
    elif any_visual_review:
        # Finding #12: Unresolved OCR visual review NEVER contributes a definitive pass/fail score!
        final_cit_status = "needs_visual_review"
        final_verdict = "needs_review"
    else:
        final_cit_status = "verified"
        final_verdict = verdict

    # Any degraded/failed retrieval OR paraphrase inference forces needs_review (never auto-fail/pass!)
    if retrieval_status != "complete" or (any_paraphrase_inference and final_verdict in ("pass", "fail")):
        final_verdict = "needs_review"

    return VerificationOutcome(
        retrieval_status=retrieval_status,
        citation_verification_status=final_cit_status,
        evidence_coverage_status=coverage_status,
        business_verdict=final_verdict,
        citations=citations,
        rejection_reasons=rejection_reasons,
    )
