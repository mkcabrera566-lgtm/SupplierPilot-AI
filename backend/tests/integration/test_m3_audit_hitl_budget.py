"""Milestone M3 comprehensive security, adversarial & fault-injection test suite
(ADR-006, ADR-007, ADR-009, ADR-010, ADR-011).

Covers all 25 hardened M3 controls including:
- 2-tier concurrent budget race WITH real run_id, unknown usage retention on settlement,
  individual reservation breach freeze, and private-model request/concurrency/embedding quotas.
- Fail-closed egress + pinned-IP transport (trust_env=False, follow_redirects=False).
- Adversarial anti-hallucination verifier (empty claim, substring ID spoof, table cell provenance,
  absence disguised with unrelated E-ID, OCR needs_visual_review -> needs_review, attestation provenance).
- E2E LangGraph crash recovery via lease reconciler, side-effect-free interrupt gate,
  cross-document conflict detection, pre-gate & reviewer-edit SoD superseding revisions,
  independent SoD exception grant validation, strict idempotency binding, column-level
  decision immutability, content-addressed create-only report verification, and reject re-evaluation.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from reportlab.pdfgen import canvas
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.adapters.llm.egress import build_pinned_httpx_client, validate_llm_egress
from app.adapters.storage.local_fs import LocalFSBackend
from app.core.config import Settings
from app.core.db.engine import build_engine, build_session_factory
from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.core.queue.leases import reconcile_expired_leases
from app.core.queue.outbox import OutboxRecord, publish_pending_outbox
from app.core.queue.scheduler import admit_fair_batch
from app.core.security import hash_password
from app.main import create_app
from app.modules.audits.citation_verifier import (
    AuthorizedEvidenceAnchor,
    verify_model_evaluation,
)
from app.modules.audits.scoring import ScoreInputItem, compute_deterministic_risk_score
from app.modules.audits.workflow.saver import TenantAwarePostgresSaver
from app.modules.documents.ports.storage import StorageError
from app.modules.governance.budget_ledger import (
    mark_reservation_unknown,
    reconcile_unknown_reservation,
    record_embedding_usage,
    reserve_budget_attempt,
    settle_reservation,
    update_tenant_budget_cap,
)
from app.modules.governance.ports.llm import (
    BudgetExceededError,
    EgressPolicyViolationError,
    RawProviderUsage,
    StrictAdmissionPricingError,
)
from app.worker.audit_pipeline import execute_audit_resume_step, execute_audit_run_step
from app.worker.pipeline import execute_parse_step
from app.worker.runner import _is_resume_audit_record


def _load_test_settings(tmp_path: Path) -> Settings:
    env_path = Path(__file__).resolve().parents[3] / ".env"
    base = Settings(_env_file=env_path)
    return base.model_copy(
        update={"storage_backend": "localfs", "storage_local_path": str(tmp_path / "storage")}
    )


@pytest_asyncio.fixture
async def live_db(tmp_path: Path):
    settings = _load_test_settings(tmp_path)
    app_engine = build_engine(settings.app_db_url, pool_size=6, max_overflow=4)
    app_factory = build_session_factory(app_engine)
    storage = LocalFSBackend(Path(settings.storage_local_path))
    yield settings, app_factory, storage
    await app_engine.dispose()


# ---------------------------------------------------------------------------
# M3.1: Atomic Budget Ledger & Fail-Closed Pinned Egress Tests (ADR-009)
# ---------------------------------------------------------------------------


def test_egress_guard_fail_closed_and_pinned_transport():
    # Cloud providers blocked under private_network_only
    with pytest.raises(EgressPolicyViolationError):
        validate_llm_egress(
            provider="openai",
            base_url="https://api.openai.com/v1",
            egress_policy="private_network_only",
            allowed_providers=["openai", "local_deterministic"],
        )
    # Missing base_url for openai_compatible MUST fail closed (Finding #5)
    with pytest.raises(EgressPolicyViolationError):
        validate_llm_egress(
            provider="openai_compatible",
            base_url=None,
            egress_policy="private_network_only",
            allowed_providers=["openai_compatible"],
        )
    # Public IP literal blocked under private_network_only
    with pytest.raises(EgressPolicyViolationError):
        validate_llm_egress(
            provider="openai_compatible",
            base_url="http://8.8.8.8:8000/v1",
            egress_policy="private_network_only",
            allowed_providers=["openai_compatible"],
        )
    # Cloud metadata SSRF target blocked unconditionally even under allow_configured
    with pytest.raises(EgressPolicyViolationError):
        validate_llm_egress(
            provider="openai_compatible",
            base_url="http://169.254.169.254/latest/meta-data",
            egress_policy="allow_configured",
            allowed_providers=["openai_compatible"],
        )
    # Private loopback allowed under private_network_only and returns pinned ValidatedEndpoint
    ep = validate_llm_egress(
        provider="openai_compatible",
        base_url="http://127.0.0.1:11434/v1",
        egress_policy="private_network_only",
        allowed_providers=["openai_compatible"],
    )
    assert ep is not None
    assert ep.pinned_ip == "127.0.0.1"
    assert ep.port == 11434

    client = build_pinned_httpx_client(ep)
    assert client.follow_redirects is False
    assert client._trust_env is False


async def test_budget_ledger_2tier_race_unknown_retention_and_overage_freeze(live_db):
    """ADR-009: 2-tier concurrent race WITH run_id, unknown usage retention inside settlement,
    individual reservation breach freeze, and private-model concurrency/request/embedding quotas.
    """
    _, app_factory, _ = live_db
    tid = uuid4()
    sup_id = new_uuid7()
    proj_id = new_uuid7()
    run_id = new_uuid7()
    period = "2099-02"

    try:
        # Seed real supplier -> audit_project -> audit_run so both tenant & run tiers contend!
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(
                text("INSERT INTO suppliers (tenant_id, id, legal_name) VALUES (:t, :id, 'Budget Corp')"),
                {"t": tid, "id": sup_id},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO audit_projects (tenant_id, id, supplier_id, title, status)
                    VALUES (:t, :pid, :sid, 'Budget Run Project', 'active')
                    """
                ),
                {"t": tid, "pid": proj_id, "sid": sup_id},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO audit_runs (
                        tenant_id, id, project_id, status, graph_version, state_schema_version,
                        langgraph_pkg_version, serializer_format_version, rules_version,
                        prompt_version, model_config_version, frozen_manifest_json,
                        budget_cap_usd, budget_cap_tokens, initiated_by
                    )
                    VALUES (
                        :t, :rid, :pid, 'running', 'audit_graph_v1', '1.0',
                        '0.6.11', 'jsonplus-v1', 'rules-v1',
                        'prompt-v1', 'local-v1', '{}'::jsonb,
                        0.001400, 100000, :uid
                    )
                    """
                ),
                {"t": tid, "rid": run_id, "pid": proj_id, "uid": uuid4()},
            )

        # 1. Strict mode rejects unknown model pricing
        with pytest.raises(StrictAdmissionPricingError):
            await reserve_budget_attempt(
                app_factory,
                tenant_id=tid,
                run_id=run_id,
                provider="unknown_vendor",
                model_version="mystery-1",
                capability_tier="balanced",
                estimated_input_tokens=500,
                max_output_tokens=200,
                serialized_payload_bytes=500,
                billing_period=period,
            )

        # 2. Configure tenant cap higher than run cap so run tier cap (0.001400 USD) limits to exactly 2 concurrent calls!
        # Each gpt-4o-mini call with 1000 payload bytes + 256 framing + 500 output:
        # (1256 * 0.15 + 500 * 0.60) / 1e6 = 0.000489 USD -> 2 calls = 0.000978 <= 0.001400, 3 calls = 0.001467 > 0.001400
        await update_tenant_budget_cap(
            app_factory,
            tenant_id=tid,
            actor_user_id=uuid4(),
            cap_usd=Decimal("0.010000"),
            cap_tokens=500000,
            billing_period=period,
        )

        async def _try_reserve():
            return await reserve_budget_attempt(
                app_factory,
                tenant_id=tid,
                run_id=run_id,
                provider="openai",
                model_version="gpt-4o-mini",
                capability_tier="balanced",
                estimated_input_tokens=1000,
                max_output_tokens=500,
                serialized_payload_bytes=1000,
                billing_period=period,
            )

        results = await asyncio.gather(*[_try_reserve() for _ in range(6)], return_exceptions=True)
        succeeded = [r for r in results if not isinstance(r, Exception)]
        rejected = [r for r in results if isinstance(r, BudgetExceededError)]
        assert len(succeeded) == 2
        assert len(rejected) == 4

        # 3. Finding #4 (P0): Successful response with MISSING usage (usage_status='unknown') MUST retain BOTH tier reservations!
        r1, r2 = succeeded[0], succeeded[1]
        unk_settle = await settle_reservation(
            app_factory,
            reservation=r1,
            usage=RawProviderUsage(input_tokens=0, output_tokens=0, usage_status="unknown"),
            provider_request_id="req-missing-usage",
        )
        assert unk_settle["status"] == "unknown"

        async with tenant_transaction(app_factory, tid) as session:
            tb_res = Decimal(
                await session.scalar(
                    text("SELECT reserved_usd FROM tenant_budgets WHERE tenant_id = :tid AND billing_period = :p"),
                    {"tid": tid, "p": period},
                )
            )
            rb_res = Decimal(
                await session.scalar(
                    text("SELECT reserved_usd FROM audit_runs WHERE tenant_id = :tid AND id = :rid"),
                    {"tid": tid, "rid": run_id},
                )
            )
            assert tb_res == r1.reserved_usd + r2.reserved_usd
            assert rb_res == r1.reserved_usd + r2.reserved_usd

        # 4. Finding #6: Actual usage exceeding INDIVIDUAL reservation freezes BOTH tiers even when tenant cap still has headroom!
        settle_res = await settle_reservation(
            app_factory,
            reservation=r2,
            usage=RawProviderUsage(input_tokens=5000, output_tokens=1200, usage_status="reported"),
        )
        assert settle_res["status"] == "overage_settled"
        assert settle_res["overage_frozen"] is True

        # Idempotent replay returns exact same settlement without double-charging!
        replay_res = await settle_reservation(
            app_factory,
            reservation=r2,
            usage=RawProviderUsage(input_tokens=5000, output_tokens=1200, usage_status="reported"),
        )
        assert replay_res["idempotent_replay"] is True

        # Frozen budget immediately rejects new calls AND embedding usage!
        with pytest.raises(BudgetExceededError, match="frozen"):
            await reserve_budget_attempt(
                app_factory,
                tenant_id=tid,
                run_id=run_id,
                provider="local_deterministic",
                model_version="sp-audit-rules-v1",
                capability_tier="fast",
                estimated_input_tokens=100,
                max_output_tokens=100,
                serialized_payload_bytes=100,
                billing_period=period,
            )
        with pytest.raises(BudgetExceededError, match="frozen"):
            await record_embedding_usage(
                app_factory,
                tenant_id=tid,
                run_id=run_id,
                token_count=32,
                billing_period=period,
            )

        # 5. Finding #24: Private zero-price model concurrency quota enforcement
        period_priv = "2099-03"
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO tenant_budgets (
                        tenant_id, billing_period, cap_usd, cap_tokens,
                        max_requests_per_period, max_concurrent_llm_calls
                    )
                    VALUES (:tid, :p, 100.0, 1000000, 100, 1)
                    """
                ),
                {"tid": tid, "p": period_priv},
            )
        c1 = await reserve_budget_attempt(
            app_factory,
            tenant_id=tid,
            run_id=None,
            provider="local_deterministic",
            model_version="sp-audit-rules-v1",
            capability_tier="fast",
            estimated_input_tokens=50,
            max_output_tokens=50,
            serialized_payload_bytes=50,
            billing_period=period_priv,
        )
        with pytest.raises(BudgetExceededError, match="concurrent"):
            await reserve_budget_attempt(
                app_factory,
                tenant_id=tid,
                run_id=None,
                provider="local_deterministic",
                model_version="sp-audit-rules-v1",
                capability_tier="fast",
                estimated_input_tokens=50,
                max_output_tokens=50,
                serialized_payload_bytes=50,
                billing_period=period_priv,
            )
        await mark_reservation_unknown(app_factory, reservation=c1, reason="cleanup")
        # P0 #4: Audited reconciliation of retained 'unknown' reservation once authoritative usage arrives
        rec_unk = await reconcile_unknown_reservation(
            app_factory,
            tenant_id=tid,
            attempt_id=c1.attempt_id,
            authoritative_usage=RawProviderUsage(input_tokens=40, output_tokens=20, usage_status="reported"),
            reconciled_by=uuid4(),
            reconciliation_note="Authoritative billing invoice matched",
        )
        assert rec_unk["status"] == "settled"
        assert rec_unk["settled_tokens"] == 60
    finally:
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(text("DELETE FROM llm_budget_reservations WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM run_stream_events WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM audit_runs WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM audit_projects WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM suppliers WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM tenant_budgets WHERE tenant_id = :tid"), {"tid": tid})


# ---------------------------------------------------------------------------
# M3.2: Adversarial Anti-Hallucination Citation Verifier & Scoring (ADR-006)
# ---------------------------------------------------------------------------


def test_adversarial_citation_verifier_and_scoring():
    anchor_text = AuthorizedEvidenceAnchor(
        evidence_id="E1",
        document_version_id=new_uuid7(),
        parse_id=new_uuid7(),
        chunk_id=new_uuid7(),
        document_sha256=b"\xab" * 32,
        content="Certificate ISO-9001 CERT-2026-8899 expires on 2026-11-30. 不得使用过期证书。",
        provenance={"contract_version": "1.0", "page": 1, "regions": [{"bbox": [10, 20, 100, 40]}]},
        source_type="native_text",
    )
    anchor_ocr = AuthorizedEvidenceAnchor(
        evidence_id="E2",
        document_version_id=new_uuid7(),
        parse_id=new_uuid7(),
        chunk_id=new_uuid7(),
        document_sha256=b"\xcd" * 32,
        content="Batch LOT-O0123 inspected 2026-05-01 passed",
        provenance={"contract_version": "1.0", "page": 2, "source_type": "ocr"},
        source_type="ocr",
        ocr_confidence=0.78,
    )
    anchor_excel = AuthorizedEvidenceAnchor(
        evidence_id="E3",
        document_version_id=new_uuid7(),
        parse_id=new_uuid7(),
        chunk_id=new_uuid7(),
        document_sha256=b"\xef" * 32,
        content="Cell B2 value 99.5% pass rate",
        provenance={"contract_version": "1.0", "locator_kind": "excel_cell", "sheet_name": "QC", "cell_ref": "B2"},
        source_type="table_cell",
    )
    ctx = {"E1": anchor_text, "E2": anchor_ocr, "E3": anchor_excel}

    # 1. Adversarial date flip (2026-11-30 vs 2026-11-03) -> MUST reject!
    r_date = verify_model_evaluation(
        proposed_verdict="pass",
        claims=[{"evidence_id": "E1", "claim_text": "Certificate valid until 2026-11-03"}],
        allowed_context=ctx,
        retrieval_status="complete",
    )
    assert r_date.citation_verification_status == "rejected"
    assert r_date.business_verdict == "needs_review"

    # 2. Finding #10: Empty claim text -> MUST reject!
    r_empty_claim = verify_model_evaluation(
        proposed_verdict="pass",
        claims=[{"evidence_id": "E1", "claim_text": "   "}],
        allowed_context=ctx,
        retrieval_status="complete",
    )
    assert r_empty_claim.citation_verification_status == "rejected"
    assert r_empty_claim.business_verdict == "needs_review"

    # 3. Finding #10: Substring identifier spoof ("ISO-900" vs "ISO-9001") -> MUST reject!
    r_sub_id = verify_model_evaluation(
        proposed_verdict="pass",
        claims=[{"evidence_id": "E1", "claim_text": "Certificate ISO-900 confirmed"}],
        allowed_context=ctx,
        retrieval_status="complete",
    )
    assert r_sub_id.citation_verification_status == "rejected"
    assert r_sub_id.business_verdict == "needs_review"

    # 4. Finding #10: Table cell checked against structured provenance (B9 != B2) -> MUST reject!
    r_cell = verify_model_evaluation(
        proposed_verdict="pass",
        claims=[{"evidence_id": "E3", "claim_text": "Pass rate 99.5% in cell", "citation_kind": "table_cell", "cell_ref": "B9"}],
        allowed_context=ctx,
        retrieval_status="complete",
    )
    assert r_cell.citation_verification_status == "rejected"
    assert r_cell.business_verdict == "needs_review"

    # 5. Finding #10: Absence conclusion accompanied by unrelated citation CANNOT bypass attestation!
    r_disguised_absent = verify_model_evaluation(
        proposed_verdict="fail",
        claims=[{"evidence_id": "E1", "claim_text": "Missing evidence for RoHS compliance not provided"}],
        allowed_context=ctx,
        retrieval_status="complete",
        allow_missing_evidence_fail=True,
        has_missing_evidence_attestation=False,
    )
    assert r_disguised_absent.business_verdict == "needs_review"

    # 6. Finding #12: OCR low confidence -> MUST escalate to needs_visual_review AND keep verdict=needs_review!
    r_ocr = verify_model_evaluation(
        proposed_verdict="pass",
        claims=[{"evidence_id": "E2", "claim_text": "Batch passed on 2026-05-01"}],
        allowed_context=ctx,
        retrieval_status="complete",
    )
    assert r_ocr.citation_verification_status == "needs_visual_review"
    assert r_ocr.business_verdict == "needs_review"
    assert r_ocr.citations[0].citation_kind == "ocr_region"

    # 7. Finding #11: Formal missing-evidence fail requires attestation_id and emits attestation provenance citation!
    att_id = new_uuid7()
    r_attested = verify_model_evaluation(
        proposed_verdict="fail",
        claims=[],
        allowed_context={},
        retrieval_status="complete",
        allow_missing_evidence_fail=True,
        has_missing_evidence_attestation=True,
        is_missing_evidence_claim=True,
        attestation_id=att_id,
        attestation_meta={"manifest_hash_hex": "a" * 64, "notes": "Checked all 2 PDFs; no RoHS doc."},
    )
    assert r_attested.business_verdict == "fail"
    assert r_attested.attestation_id == att_id
    assert len(r_attested.citations) == 1
    assert r_attested.citations[0].citation_kind == "missing_evidence_attestation"
    assert r_attested.citations[0].anchor_json["attestation_id"] == str(att_id)

    # 8. Deterministic risk scoring engine
    score = compute_deterministic_risk_score(
        [
            ScoreInputItem(verdict="pass", severity="major", weight=Decimal(50)),
            ScoreInputItem(verdict="fail", severity="critical", weight=Decimal(50)),
        ]
    )
    assert score.overall_score == Decimal("50.00")
    assert score.risk_tier == "critical"

    # 9. Finding #17: Resume dispatch helper handles BOTH first delivery AND redelivery!
    assert _is_resume_audit_record(
        OutboxRecord(id=uuid4(), tenant_id=uuid4(), event_type="approval.decision_resume", target_queue="audit", payload={"step_key": "resume_audit_run"}, attempts=0)
    )
    assert _is_resume_audit_record(
        OutboxRecord(id=uuid4(), tenant_id=uuid4(), event_type="audit_run_resume.redelivery", target_queue="audit", payload={"job_type": "audit_run_resume"}, attempts=1)
    )


# ---------------------------------------------------------------------------
# M3.3 & M3.4: Full E2E LangGraph Crash Recovery, Cross-Doc Consistency,
#              Person-Level SoD Attacks, Independent Exceptions, Immutable Package,
#              Report Digest/Bytes Verification & Reject Re-Evaluation Cycle
# ---------------------------------------------------------------------------


async def test_e2e_langgraph_hardened_sod_consistency_and_report_integrity(tmp_path: Path):
    settings = _load_test_settings(tmp_path)
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        slug = f"m3-e2e-{uuid4().hex[:8]}"
        admin_email = f"admin-{uuid4().hex[:6]}@m3.local"
        auditor_email = f"auditor-{uuid4().hex[:6]}@m3.local"
        reviewer1_email = f"reviewer1-{uuid4().hex[:6]}@m3.local"
        reviewer2_email = f"reviewer2-{uuid4().hex[:6]}@m3.local"
        password = "M3-Strong-Password-2026!"

        tenant_id = new_uuid7()
        other_tenant_id = new_uuid7()
        admin_id, auditor_id, reviewer1_id, reviewer2_id = new_uuid7(), new_uuid7(), new_uuid7(), new_uuid7()
        pw_hash = hash_password(password)

        async with app.state.auth_engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type)
                    VALUES (:id, :slug, 'M3 E2E Corp', 'active', 'multi_tenant')
                    """
                ),
                {"id": tenant_id, "slug": slug},
            )
            for uid, email, disp, role in (
                (admin_id, admin_email, "Admin Initiator", "tenant_admin"),
                (auditor_id, auditor_email, "Auditor Editor", "auditor"),
                (reviewer1_id, reviewer1_email, "Reviewer One", "reviewer"),
                (reviewer2_id, reviewer2_email, "Reviewer Two", "reviewer"),
            ):
                await conn.execute(
                    text(
                        """
                        INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status)
                        VALUES (:id, :email, :pw, :disp, 'active')
                        """
                    ),
                    {"id": uid, "email": email, "pw": pw_hash, "disp": disp},
                )
                await conn.execute(
                    text(
                        """
                        INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version)
                        VALUES (:tid, :uid, :role, 'active', 1)
                        """
                    ),
                    {"tid": tenant_id, "uid": uid, "role": role},
                )

        # Create TWO PDFs with a deliberate cross-document date conflict on CERT-2026-9901 (Finding #25)!
        pdf1_path = tmp_path / "m3_iso_primary.pdf"
        c = canvas.Canvas(str(pdf1_path), pagesize=(595, 842))
        c.drawString(60, 760, "ISO 9001:2015 Quality Management Certificate CERT-2026-9901")
        c.drawString(60, 720, "Status: Certified and Compliant Valid until 2027-12-31")
        c.drawString(60, 680, "Environmental ISO 14001 audit passed on 2026-06-15")
        c.showPage()
        c.save()

        pdf2_path = tmp_path / "m3_iso_annex.pdf"
        c2 = canvas.Canvas(str(pdf2_path), pagesize=(595, 842))
        c2.drawString(60, 760, "Supplier Annex Record for CERT-2026-9901")
        c2.drawString(60, 720, "Previous expiry date listed as 2025-12-31 for CERT-2026-9901")
        c2.showPage()
        c2.save()

        origin_h = {"Origin": "http://127.0.0.1:5173"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:5173",
        ) as client:
            async def _login(email: str) -> str:
                client.cookies.clear()
                boot = await client.get("/api/v1/auth/csrf-bootstrap", headers=origin_h)
                csrf = boot.json()["csrf_token"]
                resp = await client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": password},
                    headers={**origin_h, "X-CSRF-Token": csrf},
                )
                assert resp.status_code == 200, resp.text
                return resp.json()["access_token"]

            admin_h = {"Authorization": f"Bearer {await _login(admin_email)}"}
            auditor_h = {"Authorization": f"Bearer {await _login(auditor_email)}"}
            reviewer1_h = {"Authorization": f"Bearer {await _login(reviewer1_email)}"}
            reviewer2_h = {"Authorization": f"Bearer {await _login(reviewer2_email)}"}

            # 1. Create Supplier + 3-Item Audit Template + Project + Project Memberships
            sup = (
                await client.post(
                    "/api/v1/suppliers",
                    json={"legal_name": "Delta Precision", "code": f"SUP-{uuid4().hex[:5]}"},
                    headers=admin_h,
                )
            ).json()

            tpl = (
                await client.post(
                    "/api/v1/templates",
                    json={
                        "name": f"ISO Audit Template {uuid4().hex[:5]}",
                        "version": 1,
                        "standard_code": "ISO-9001",
                        "items": [
                            {
                                "item_code": "QMS-01",
                                "title": "ISO 9001 Certification",
                                "requirement_text": "Verify valid ISO 9001:2015 certificate CERT-2026-9901",
                                "weight": "40.00",
                                "severity_default": "critical",
                            },
                            {
                                "item_code": "EMS-02",
                                "title": "ISO 14001 Environmental Compliance",
                                "requirement_text": "Verify ISO 14001 environmental audit passed",
                                "weight": "30.00",
                                "severity_default": "major",
                            },
                            {
                                "item_code": "SAF-03",
                                "title": "Chemical Safety Disclosure",
                                "requirement_text": "Verify chemical safety record compliance",
                                "weight": "30.00",
                                "severity_default": "minor",
                            },
                        ],
                    },
                    headers=admin_h,
                )
            ).json()

            proj = (
                await client.post(
                    "/api/v1/projects",
                    json={"supplier_id": sup["id"], "template_id": tpl["id"], "title": "M3 Annual Supplier Audit"},
                    headers=admin_h,
                )
            ).json()
            proj_id = proj["id"]

            for uid, role in ((auditor_id, "auditor"), (reviewer1_id, "reviewer"), (reviewer2_id, "reviewer")):
                assert (
                    await client.put(
                        f"/api/v1/projects/{proj_id}/members",
                        json={"user_id": str(uid), "project_role": role},
                        headers=admin_h,
                    )
                ).status_code == 200

            # 2. Upload, attach & parse BOTH PDFs
            for fname, fpath in (("m3_iso_primary.pdf", pdf1_path), ("m3_iso_annex.pdf", pdf2_path)):
                up = (
                    await client.post(
                        "/api/v1/documents/upload",
                        files={"file": (fname, fpath.read_bytes(), "application/pdf")},
                        data={"title": fname, "supplier_id": sup["id"]},
                        headers={**admin_h, "Idempotency-Key": f"up-{uuid4().hex}"},
                    )
                ).json()
                assert (
                    await client.post(
                        f"/api/v1/projects/{proj_id}/documents/{up['version_id']}",
                        headers=admin_h,
                    )
                ).status_code == 204

            admitted_parse = await admit_fair_batch(
                app.state.app_session_factory, tenant_ids=[tenant_id], resource_pool="parsing"
            )
            assert len(admitted_parse) == 2
            for adm in admitted_parse:
                await execute_parse_step(
                    app.state.app_session_factory,
                    app.state.storage,
                    tenant_id=tenant_id,
                    step_id=adm.step_id,
                    lease_owner="m3-parser",
                    enable_ocr=False,
                    use_sandbox=False,
                )

            # 3. Start Audit Run (with idempotency binding check - Finding #21)
            run_idem = f"run-{uuid4().hex}"
            run_resp = await client.post(
                f"/api/v1/projects/{proj_id}/runs",
                json={"budget_cap_usd": "10.000000", "budget_cap_tokens": 200000},
                headers={**admin_h, "Idempotency-Key": run_idem},
            )
            assert run_resp.status_code == 201, run_resp.text
            run_id = run_resp.json()["id"]

            # Reusing same Idempotency-Key with different payload MUST return 409 Conflict!
            conflict_run = await client.post(
                f"/api/v1/projects/{proj_id}/runs",
                json={"budget_cap_usd": "99.000000", "budget_cap_tokens": 200000},
                headers={**admin_h, "Idempotency-Key": run_idem},
            )
            assert conflict_run.status_code == 409

            admitted_audit = await admit_fair_batch(
                app.state.app_session_factory, tenant_ids=[tenant_id], resource_pool="audit"
            )
            assert len(admitted_audit) == 1
            step_id = admitted_audit[0].step_id

            # 4. Fault Injection (ADR-007): kill worker after 1/3 items -> reconcile via real lease reconciler!
            crash_res = await execute_audit_run_step(
                app.state.app_session_factory,
                app.state.storage,
                settings,
                tenant_id=tenant_id,
                step_id=step_id,
                lease_owner="worker-crash-1",
                stop_after_items=1,
                auth_session_factory=app.state.auth_session_factory,
            )
            assert crash_res["outcome"] == "failed"

            # Advance retry timer and run REAL reconcile_expired_leases -> emits redelivery outbox!
            async with tenant_transaction(app.state.app_session_factory, tenant_id) as session:
                await session.execute(
                    text("UPDATE job_steps SET next_attempt_at = clock_timestamp() - interval '1 second' WHERE id = :sid"),
                    {"sid": step_id},
                )
                rec_stats = await reconcile_expired_leases(session, tenant_id=tenant_id)
                assert rec_stats["requeued"] >= 1

            resume_after_crash = await execute_audit_run_step(
                app.state.app_session_factory,
                app.state.storage,
                settings,
                tenant_id=tenant_id,
                step_id=step_id,
                lease_owner="worker-recover-2",
                auth_session_factory=app.state.auth_session_factory,
            )
            assert resume_after_crash["outcome"] == "awaiting_approval"
            assert resume_after_crash["gate_revision"] == 1
            checkpoint_id = resume_after_crash["checkpoint_id"]
            assert checkpoint_id

            # Verify item 1 was NOT re-run (only 3 total LLM reservations across all 3 items, not 4!)
            async with tenant_transaction(app.state.app_session_factory, tenant_id) as session:
                llm_calls = int(
                    await session.scalar(
                        text("SELECT COUNT(*) FROM llm_budget_reservations WHERE tenant_id = :tid AND run_id = :rid"),
                        {"tid": tenant_id, "rid": run_id},
                    )
                    or 0
                )
                assert llm_calls == 3

            # 5. Finding #25: Verify real cross-document date conflict was detected & exposed!
            run_detail = (await client.get(f"/api/v1/runs/{run_id}", headers=reviewer1_h)).json()
            assert run_detail["snapshot_seq"] >= 4
            assert any("CROSS_DOC_DATE_CONFLICT" in w for w in run_detail["consistency_warnings"])

            # 6. Cross-Tenant LangGraph Checkpoint RLS Negative Test (ADR-002, ADR-007)
            saver = TenantAwarePostgresSaver(settings.app_db_url)
            own_cp = saver.get_tuple({"configurable": {"tenant_id": str(tenant_id), "thread_id": f"run:{run_id}:rev1"}})
            assert own_cp is not None
            other_cp = saver.get_tuple({"configurable": {"tenant_id": str(other_tenant_id), "thread_id": f"run:{run_id}:rev1"}})
            assert other_cp is None

            # 7. Approval Queue shows pending request rev 1 with consistency warnings
            approvals = (await client.get("/api/v1/approvals?status=pending", headers=reviewer1_h)).json()
            assert len(approvals) == 1
            ar1_id = approvals[0]["approval_id"]
            ar1_digest = approvals[0]["content_digest_hex"]
            ar1_detail = (await client.get(f"/api/v1/approvals/{ar1_id}", headers=reviewer1_h)).json()
            assert any("CROSS_DOC_DATE_CONFLICT" in w for w in ar1_detail["consistency_warnings"])

            # 8. Finding #1 (P0): Initiator CANNOT authorize their own SoD exception with arbitrary string!
            self_exc = await client.post(
                f"/api/v1/approvals/{ar1_id}/decision",
                json={
                    "decision": "approve",
                    "content_digest_hex": ar1_digest,
                    "comment": "Self-approved with fake exception",
                    "sod_exception_ref": "JIRA-FAKE-999",
                },
                headers={**admin_h, "Idempotency-Key": f"sod-fake-{uuid4().hex}"},
            )
            assert self_exc.status_code == 403
            assert "APPROVAL_SOD_VIOLATION" in self_exc.text

            # 9. Auditor overrides finding -> invalidates rev 1 & rolls rev 2 with new full package digest!
            findings = (await client.get(f"/api/v1/runs/{run_id}/findings", headers=auditor_h)).json()
            assert len(findings) == 3
            ov_res = await client.patch(
                f"/api/v1/runs/{run_id}/findings/{findings[0]['finding_id']}",
                json={
                    "final_verdict": "pass",
                    "final_severity": "minor",
                    "override_notes": "Verified original certificate stamp",
                },
                headers=auditor_h,
            )
            assert ov_res.status_code == 200
            ar2_id = ov_res.json()["new_approval_id"]
            ar2_digest = ov_res.json()["new_content_digest_hex"]
            assert ar2_id and ar2_id != ar1_id
            assert ar2_digest != ar1_digest

            # Stale rev 1 is now invalidated -> 409!
            stale_rev1 = await client.post(
                f"/api/v1/approvals/{ar1_id}/decision",
                json={"decision": "approve", "content_digest_hex": ar1_digest, "comment": "Stale rev1"},
                headers={**reviewer1_h, "Idempotency-Key": f"stale1-{uuid4().hex}"},
            )
            assert stale_rev1.status_code == 409

            # 10. Finding #2 (P0): Reviewer 1 submits `approve_with_edits` -> creates rev 3 requiring INDEPENDENT signer!
            edit_res = await client.post(
                f"/api/v1/approvals/{ar2_id}/decision",
                json={
                    "decision": "approve_with_edits",
                    "content_digest_hex": ar2_digest,
                    "comment": "Adjusted SAF-03 verdict after annex check",
                    "edits": [
                        {
                            "finding_id": findings[2]["finding_id"],
                            "final_verdict": "pass",
                            "final_severity": "observation",
                            "override_notes": "Confirmed chemical disclosure in annex",
                        }
                    ],
                },
                headers={**reviewer1_h, "Idempotency-Key": f"ed2-{uuid4().hex}"},
            )
            assert edit_res.status_code == 200, edit_res.text
            assert edit_res.json()["requires_independent_approval"] is True
            ar3_id = edit_res.json()["superseded_by_approval_id"]
            ar3_digest = edit_res.json()["new_content_digest_hex"]
            assert ar3_id and ar3_id != ar2_id

            # Reviewer 1 CANNOT self-approve rev 3 because Reviewer 1 just edited it (SoD)!
            r1_self = await client.post(
                f"/api/v1/approvals/{ar3_id}/decision",
                json={"decision": "approve", "content_digest_hex": ar3_digest, "comment": "Self approve my edit"},
                headers={**reviewer1_h, "Idempotency-Key": f"r1self-{uuid4().hex}"},
            )
            assert r1_self.status_code == 403
            assert "APPROVAL_SOD_VIOLATION" in r1_self.text

            # Independent Reviewer 2 approves rev 3 -> succeeds (200) & moves run to resuming!
            dec_idem = f"dec3-{uuid4().hex}"
            valid_dec = await client.post(
                f"/api/v1/approvals/{ar3_id}/decision",
                json={"decision": "approve", "content_digest_hex": ar3_digest, "comment": "Independently verified rev 3"},
                headers={**reviewer2_h, "Idempotency-Key": dec_idem},
            )
            assert valid_dec.status_code == 200, valid_dec.text
            decision_id = valid_dec.json()["decision_id"]
            approved_gate_rev = valid_dec.json()["gate_revision"]
            assert approved_gate_rev == 3

            # Finding #21: Conflicting idempotency replay with different comment returns 409!
            bad_replay = await client.post(
                f"/api/v1/approvals/{ar3_id}/decision",
                json={"decision": "approve", "content_digest_hex": ar3_digest, "comment": "Tampered replay"},
                headers={**reviewer2_h, "Idempotency-Key": dec_idem},
            )
            assert bad_replay.status_code == 409

            # Finding #2: Editing findings while run is `resuming` is STRICTLY BLOCKED (409)!
            edit_while_resuming = await client.patch(
                f"/api/v1/runs/{run_id}/findings/{findings[0]['finding_id']}",
                json={"final_verdict": "fail", "final_severity": "critical", "override_notes": "Post-approval tamper"},
                headers=auditor_h,
            )
            assert edit_while_resuming.status_code == 409

            # P0 #2: Signed approval_requests package_snapshot_json & content_digest_sha256 are immutable!
            for bad_ar_sql in (
                "UPDATE approval_requests SET package_snapshot_json = '{}'::jsonb WHERE id = :aid",
                "UPDATE approval_requests SET content_digest_sha256 = decode('00', 'hex') WHERE id = :aid",
            ):
                with pytest.raises(DBAPIError, match="permission denied|immutable"):
                    async with tenant_transaction(app.state.app_session_factory, tenant_id) as session:
                        await session.execute(text(bad_ar_sql), {"aid": ar3_id})

            # Finding #23: Defense-in-depth blocks DELETE and mutating UPDATE on decided_at/idempotency_key/decision!
            for bad_sql in (
                "DELETE FROM approval_decisions WHERE id = :did",
                "UPDATE approval_decisions SET decision = 'reject' WHERE id = :did",
                "UPDATE approval_decisions SET decided_at = now() WHERE id = :did",
                "UPDATE approval_decisions SET idempotency_key = 'tampered' WHERE id = :did",
            ):
                with pytest.raises(DBAPIError, match="permission denied|append-only|immutable"):
                    async with tenant_transaction(app.state.app_session_factory, tenant_id) as session:
                        await session.execute(text(bad_sql), {"did": decision_id})

            # 11. Outbox publish + Fenced LangGraph Resume -> Report generated & Run Completed!
            dispatched: list[OutboxRecord] = []
            pub_cnt = await publish_pending_outbox(
                app.state.app_session_factory, tenant_id=tenant_id, dispatch_fn=dispatched.append
            )
            assert pub_cnt >= 1
            resume_rec = next(r for r in dispatched if r.event_type == "approval.decision_resume")
            resume_step_id = resume_rec.payload["step_id"]

            resumed = await execute_audit_resume_step(
                app.state.app_session_factory,
                app.state.storage,
                settings,
                tenant_id=tenant_id,
                step_id=resume_step_id,
                lease_owner="worker-resume-1",
                auth_session_factory=app.state.auth_session_factory,
            )
            assert resumed["outcome"] == "completed"
            assert resumed["final_status"] == "completed"
            assert resumed["report_revision"] == approved_gate_rev  # Finding #3: exact approved gate revision!

            # 12. Verify report revision, DB content_sha256, stored bytes, AND create-only immutability (Findings #2, #3, #15)!
            async with tenant_transaction(app.state.app_session_factory, tenant_id) as session:
                rep_row = (
                    await session.execute(
                        text(
                            """
                            SELECT id, report_revision, approval_decision_id, storage_key, content_sha256
                            FROM audit_reports
                            WHERE tenant_id = :tid AND run_id = :rid
                            """
                        ),
                        {"tid": tenant_id, "rid": run_id},
                    )
                ).mappings().one()
                assert int(rep_row["report_revision"]) == approved_gate_rev
                assert str(rep_row["approval_decision_id"]) == str(decision_id)

                size = app.state.storage.stat(rep_row["storage_key"])
                raw_bytes = b"".join(app.state.storage.open_range_stream(rep_row["storage_key"], start=0, end=size - 1))
                assert hashlib.sha256(raw_bytes).digest() == bytes(rep_row["content_sha256"])

                rep_json = json.loads(raw_bytes.decode("utf-8"))
                assert rep_json["report_revision"] == approved_gate_rev
                assert rep_json["signed_content_digest_sha256"] == ar3_digest
                assert any("CROSS_DOC_DATE_CONFLICT" in w for w in rep_json["consistency_warnings"])

                # Finding #15: Stale worker attempting to overwrite immutable report key with different bytes MUST fail!
                with pytest.raises(StorageError):
                    app.state.storage.put_stream_exclusive(
                        rep_row["storage_key"], io.BytesIO(b'{"tampered":true}'), max_bytes=1024 * 1024
                    )

            # 13. Finding #16: Verify rejection enqueues a NEW evaluation cycle (eval_rev 1 -> 2, status='queued')!
            run2_resp = await client.post(
                f"/api/v1/projects/{proj_id}/runs",
                json={"budget_cap_usd": "10.000000", "budget_cap_tokens": 200000},
                headers={**admin_h, "Idempotency-Key": f"run2-{uuid4().hex}"},
            )
            assert run2_resp.status_code == 201
            run2_id = run2_resp.json()["id"]
            adm2 = await admit_fair_batch(app.state.app_session_factory, tenant_ids=[tenant_id], resource_pool="audit")
            r2_exec = await execute_audit_run_step(
                app.state.app_session_factory,
                app.state.storage,
                settings,
                tenant_id=tenant_id,
                step_id=adm2[0].step_id,
                lease_owner="worker-r2",
                auth_session_factory=app.state.auth_session_factory,
            )
            assert r2_exec["outcome"] == "awaiting_approval"
            r2_ar_id = r2_exec["approval_request_id"]
            r2_ar_detail = (await client.get(f"/api/v1/approvals/{r2_ar_id}", headers=reviewer1_h)).json()

            rej_dec = await client.post(
                f"/api/v1/approvals/{r2_ar_id}/decision",
                json={"decision": "reject", "content_digest_hex": r2_ar_detail["content_digest_hex"], "comment": "Need re-evaluation"},
                headers={**reviewer1_h, "Idempotency-Key": f"rej-{uuid4().hex}"},
            )
            assert rej_dec.status_code == 200

            disp2: list[OutboxRecord] = []
            await publish_pending_outbox(app.state.app_session_factory, tenant_id=tenant_id, dispatch_fn=disp2.append)
            rej_rec = next(r for r in disp2 if r.event_type == "approval.decision_resume")
            rej_resumed = await execute_audit_resume_step(
                app.state.app_session_factory,
                app.state.storage,
                settings,
                tenant_id=tenant_id,
                step_id=rej_rec.payload["step_id"],
                lease_owner="worker-rej-resume",
                auth_session_factory=app.state.auth_session_factory,
            )
            assert rej_resumed["outcome"] == "completed"
            assert rej_resumed["final_status"] == "queued"

            run2_after = (await client.get(f"/api/v1/runs/{run2_id}", headers=reviewer1_h)).json()
            assert run2_after["status"] == "queued"
            assert run2_after["evaluation_revision"] == 2
