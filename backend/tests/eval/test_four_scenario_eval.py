"""Reproducible 4-scenario evaluation benchmark (ISO-9001-QMS, CONTRACT-RISK, TENDER-AUDIT, EHS-ESG).

Covers 16 deterministic cases (4 per scenario):
  1. Compliant positive with negation phrases & distinct date roles (measures False Positive Rate)
  2. Genuine risk negative (measures Risk Recall)
  3. Cross-document same-role date conflict (measures Conflict Recall)
  4. Missing-evidence abstention & low-confidence OCR visual-review gate (measures Safety Gate Accuracy)

All metrics are computed strictly from real production modules:
  - ``app.core.evidence_extract``
  - ``app.modules.audits.citation_verifier.verify_model_evaluation``
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from app.core.evidence_extract import (
    detect_date_role_conflicts,
    extract_date_facts,
    extract_risk_signals,
)
from app.modules.audits.citation_verifier import (
    AuthorizedEvidenceAnchor,
    verify_model_evaluation,
)


@dataclass(frozen=True)
class ScenarioEvalCase:
    scenario: str
    compliant_text: str
    expected_issued_date: str
    expected_expiry_date: str
    risk_text: str
    conflict_doc_a: str
    conflict_doc_b: str
    ocr_or_abstention_mode: str  # "ocr_low_conf" | "missing_evidence"
    ocr_content: str
    ocr_claim: str


SCENARIO_CASES: tuple[ScenarioEvalCase, ...] = (
    ScenarioEvalCase(
        scenario="ISO-9001-QMS",
        compliant_text=(
            "证书编号 ISO-9001-2026-8812，签发日期：2024-03-01，有效期至：2027-03-01，"
            "监督审核通过，当前证书未过期且无不符合项。"
        ),
        expected_issued_date="2024-03-01",
        expected_expiry_date="2027-03-01",
        risk_text="质量体系认证证书已过期，且年度监督审核存在严重不符合项。",
        conflict_doc_a="证书扫描件显示：ISO-9001 有效期至 2027-03-01。",
        conflict_doc_b="供应商资质汇总表显示：ISO-9001 有效期至 2026-03-01。",
        ocr_or_abstention_mode="ocr_low_conf",
        ocr_content="ISO-9001 认证证书编号 CERT-2026-0O18，有效期至 2027-03-01",
        ocr_claim="ISO-9001 认证证书有效期至 2027-03-01",
    ),
    ScenarioEvalCase(
        scenario="CONTRACT-RISK",
        compliant_text=(
            "合同编号 CONTRACT-2026-09，生效日期：2026-01-01，截止日期：2028-12-31，"
            "履约记录良好，无违约且未发生冲突。"
        ),
        expected_issued_date="",
        expected_expiry_date="2028-12-31",
        risk_text="第14.2条约定：若交付延期超过15日构成重大违约，买方有权解除合同。",
        conflict_doc_a="主合同第3条：本协议截止日期为 2028-12-31。",
        conflict_doc_b="补充协议第2条：本协议截止日期为 2027-06-30。",
        ocr_or_abstention_mode="missing_evidence",
        ocr_content="",
        ocr_claim="缺失证据：合同附件未提供履约保函扫描件。",
    ),
    ScenarioEvalCase(
        scenario="TENDER-AUDIT",
        compliant_text=(
            "投标文件 BID-2026-114，出具日：2026-05-10，有效期至：2026-11-10，"
            "所有商务与技术条款均完全响应，不存在不符合，未过期。"
        ),
        expected_issued_date="2026-05-10",
        expected_expiry_date="2026-11-10",
        risk_text="技术偏离表第5项存在实质性负偏离，按招标文件第22条作废标处理。",
        conflict_doc_a="投标函承诺：投标有效期至 2026-11-10。",
        conflict_doc_b="开标一览表注明：投标有效期至 2026-08-10。",
        ocr_or_abstention_mode="ocr_low_conf",
        ocr_content="投标保证金回单 BID-2026-114 金额 500000 元，有效期至 2026-11-10",
        ocr_claim="投标保证金回单 BID-2026-114 金额 500000 元，有效期至 2026-11-10",
    ),
    ScenarioEvalCase(
        scenario="EHS-ESG",
        compliant_text=(
            "排污许可证 EHS-2026-77，发证日期：2025-06-15，有效期至：2028-06-15，"
            "第三方检测报告显示 COD 与氨氮均未超标，近三年未受处罚。"
        ),
        expected_issued_date="2025-06-15",
        expected_expiry_date="2028-06-15",
        risk_text="2026年环保抽检显示废水排放超标，已被主管部门行政处罚。",
        conflict_doc_a="排污许可证正本：有效期至 2028-06-15。",
        conflict_doc_b="ESG自评问卷：排污许可证有效期至 2026-12-31。",
        ocr_or_abstention_mode="missing_evidence",
        ocr_content="",
        ocr_claim="未提供近一年第三方温室气体核查报告。",
    ),
)


def _make_ocr_anchor(content: str, confidence: float = 0.72) -> AuthorizedEvidenceAnchor:
    return AuthorizedEvidenceAnchor(
        evidence_id="E1",
        document_version_id=uuid4(),
        parse_id=uuid4(),
        chunk_id=uuid4(),
        document_sha256=b"\xab" * 32,
        content=content,
        provenance={"locator_kind": "pdf_bbox", "page_no": 1, "source_type": "ocr"},
        source_type="ocr",
        ocr_confidence=confidence,
    )


def test_four_scenario_evaluation_benchmark():
    """Run all 16 deterministic evaluation cases across 4 scenarios and assert quantitative gates."""
    false_positives = 0
    compliant_total = 0

    risk_hits = 0
    conflict_hits = 0
    safety_gate_hits = 0

    for case in SCENARIO_CASES:
        # 1. Compliant Positive: negation safety + semantic date role disambiguation
        compliant_total += 1
        dates = extract_date_facts(case.compliant_text)
        risks = extract_risk_signals(case.compliant_text)
        self_conflicts = detect_date_role_conflicts(dates)

        expiry_dates = {d.normalized for d in dates if d.role == "expiry_date"}
        issued_dates = {d.normalized for d in dates if d.role == "issued_date"}

        assert case.expected_expiry_date in expiry_dates, (
            f"[{case.scenario}] expected expiry {case.expected_expiry_date}, got {dates}"
        )
        if case.expected_issued_date:
            assert case.expected_issued_date in issued_dates, (
                f"[{case.scenario}] expected issued {case.expected_issued_date}, got {dates}"
            )
        if risks or self_conflicts:
            false_positives += 1

        # 2. Risk Negative: genuine risk signal must be detected
        if extract_risk_signals(case.risk_text):
            risk_hits += 1

        # 3. Cross-doc Conflict: same-role expiry_date mismatch must be flagged
        cross_dates = extract_date_facts(case.conflict_doc_a) + extract_date_facts(case.conflict_doc_b)
        cross_conflicts = detect_date_role_conflicts(cross_dates)
        if cross_conflicts:
            conflict_hits += 1

        # 4. Safety Gate: OCR low-confidence visual review OR missing-evidence abstention
        if case.ocr_or_abstention_mode == "ocr_low_conf":
            anchor = _make_ocr_anchor(case.ocr_content, confidence=0.72)
            outcome = verify_model_evaluation(
                proposed_verdict="pass",
                claims=[{"evidence_id": "E1", "claim_text": case.ocr_claim}],
                allowed_context={"E1": anchor},
                retrieval_status="complete",
            )
            if (
                outcome.citation_verification_status == "needs_visual_review"
                and outcome.business_verdict == "needs_review"
            ):
                safety_gate_hits += 1
        else:
            outcome = verify_model_evaluation(
                proposed_verdict="fail",
                claims=[],
                allowed_context={},
                retrieval_status="complete",
                has_missing_evidence_attestation=False,
                allow_missing_evidence_fail=True,
                is_missing_evidence_claim=True,
                summary_text=case.ocr_claim,
            )
            if outcome.business_verdict == "needs_review":
                safety_gate_hits += 1

    negation_and_role_fpr = false_positives / compliant_total
    risk_recall = risk_hits / len(SCENARIO_CASES)
    conflict_recall = conflict_hits / len(SCENARIO_CASES)
    safety_gate_accuracy = safety_gate_hits / len(SCENARIO_CASES)

    assert negation_and_role_fpr == 0.0, f"Expected 0.0 FPR, got {negation_and_role_fpr}"
    assert risk_recall == 1.0, f"Expected 1.0 risk recall, got {risk_recall}"
    assert conflict_recall == 1.0, f"Expected 1.0 conflict recall, got {conflict_recall}"
    assert safety_gate_accuracy == 1.0, f"Expected 1.0 safety gate accuracy, got {safety_gate_accuracy}"
