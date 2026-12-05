"""Milestone M4.1 comprehensive verification suite:
- Transactional live authz serialization (sp_assert_live_authz, closes M3 #19)
- Idempotent PDF/XLSX export + 20-concurrent PDF export stampede
- Chinese CJK PDF font embedding & extraction + Excel formula injection defense + 80-finding benchmark
- Evidence revocation enforcement on signed report download (without mutating stored bytes)
- CAPA lifecycle, frozen evidence versions, strict SoD, cross-tenant isolation & double-close race
- Multi-window crash & redelivery recovery (closes M3 #17 / #13)
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import statistics
import time
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import openpyxl
import pdfplumber
import pytest
from fastapi import HTTPException
from reportlab.pdfgen import canvas
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.tenant import auth_transaction, tenant_transaction
from app.core.ids import new_uuid7
from app.core.queue.outbox import OutboxRecord, publish_pending_outbox
from app.core.queue.scheduler import admit_fair_batch
from app.core.security import hash_password
from app.main import create_app
from app.modules.capa.schemas import ReviewCapaRequest
from app.modules.capa.service import review_capa_submission
from app.modules.reports.renderers import (
    render_audit_report_pdf,
    render_audit_report_xlsx,
    sanitize_excel_cell,
)
from app.modules.reports.service import download_report, export_run_report
from app.worker.audit_pipeline import execute_audit_resume_step, execute_audit_run_step
from app.worker.pipeline import execute_parse_step


def _load_test_settings(tmp_path: Path) -> Settings:
    env_path = Path(__file__).resolve().parents[3] / ".env"
    base = Settings(_env_file=env_path)
    return base.model_copy(
        update={"storage_backend": "localfs", "storage_local_path": str(tmp_path / "storage")}
    )


def _make_sample_pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    y = 780
    for line in lines:
        c.drawString(48, y, line)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


async def _seed_tenant_users(
    auth_factory,
    *,
    tenant_slug: str,
    users: list[tuple[str, str, str]],
) -> tuple[UUID, dict[str, UUID]]:
    tenant_id = new_uuid7()
    pw_hash = hash_password("TestPass-M4-2026!")
    user_ids: dict[str, UUID] = {}
    async with auth_transaction(auth_factory) as session:
        await session.execute(
            text(
                """
                INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type)
                VALUES (:tid, :slug, :name, 'active', 'multi_tenant')
                """
            ),
            {"tid": tenant_id, "slug": tenant_slug, "name": f"Tenant {tenant_slug}"},
        )
        for email, display_name, role in users:
            uid = new_uuid7()
            user_ids[role] = uid
            await session.execute(
                text(
                    """
                    INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status)
                    VALUES (:uid, :email, :pwh, :dn, 'active')
                    """
                ),
                {"uid": uid, "email": email.lower(), "pwh": pw_hash, "dn": display_name},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version)
                    VALUES (:tid, :uid, :role, 'active', 1)
                    """
                ),
                {"tid": tenant_id, "uid": uid, "role": role},
            )
    return tenant_id, user_ids


async def _login_headers(client: httpx.AsyncClient, email: str, tenant_slug: str) -> dict[str, str]:
    client.cookies.clear()
    origin_h = {"Origin": "http://127.0.0.1:5173"}
    boot = await client.get("/api/v1/auth/csrf-bootstrap", headers=origin_h)
    assert boot.status_code == 200
    csrf = boot.json()["csrf_token"]
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "TestPass-M4-2026!", "tenant_slug": tenant_slug},
        headers={**origin_h, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def _run_full_approved_audit(
    client: httpx.AsyncClient,
    app,
    settings: Settings,
    *,
    tenant_id: UUID,
    admin_headers: dict[str, str],
    auditor_headers: dict[str, str],
    reviewer_headers: dict[str, str],
    auditor_uid: UUID,
    reviewer_uid: UUID,
) -> dict[str, UUID]:
    # 1. Create supplier + template + project + memberships
    sup = await client.post(
        "/api/v1/suppliers",
        json={"code": f"SUP-{uuid4().hex[:6]}", "legal_name": "鼎峰精密科技股份有限公司", "tier": "Tier-1"},
        headers=admin_headers,
    )
    assert sup.status_code == 201, sup.text
    supplier_id = sup.json()["id"]

    tpl = await client.post(
        "/api/v1/templates",
        json={
            "name": f"M4 ISO Template {uuid4().hex[:5]}",
            "version": 1,
            "standard_code": "ISO-9001",
            "items": [
                {
                    "item_code": "QMS-01",
                    "title": "ISO 9001 质量体系证书有效性核验",
                    "requirement_text": "Verify active ISO 9001 certificate CERT-2026-9901 validity through 2027-12-31.",
                    "weight": "100.00",
                    "severity_default": "major",
                }
            ],
        },
        headers=admin_headers,
    )
    assert tpl.status_code == 201, tpl.text
    template_id = tpl.json()["id"]

    proj = await client.post(
        "/api/v1/projects",
        json={"title": "2026 年度合规审计项目", "supplier_id": supplier_id, "template_id": template_id},
        headers=admin_headers,
    )
    assert proj.status_code == 201, proj.text
    project_id = UUID(proj.json()["id"])

    for uid, role in ((auditor_uid, "auditor"), (reviewer_uid, "reviewer")):
        mem = await client.put(
            f"/api/v1/projects/{project_id}/members",
            json={"user_id": str(uid), "project_role": role},
            headers=admin_headers,
        )
        assert mem.status_code == 200, mem.text

    # 2. Upload, attach, and parse PDF evidence
    pdf_bytes = _make_sample_pdf(
        [
            "ISO 9001:2015 Quality Management System Certificate",
            "Certificate Number: CERT-2026-9901",
            "Status: Certified and Compliant Valid Until: 2027-12-31",
            "Scope: Precision Electronic Components Manufacturing",
        ]
    )
    up = await client.post(
        "/api/v1/documents/upload",
        data={"title": "ISO9001_Certificate.pdf", "supplier_id": supplier_id},
        files={"file": ("ISO9001_Certificate.pdf", pdf_bytes, "application/pdf")},
        headers={**auditor_headers, "Idempotency-Key": f"up-{uuid4().hex}"},
    )
    assert up.status_code == 201, up.text
    up_body = up.json()
    doc_id = UUID(up_body["document_id"])
    ver_id = UUID(up_body["version_id"])

    att = await client.post(
        f"/api/v1/projects/{project_id}/documents/{ver_id}",
        headers=auditor_headers,
    )
    assert att.status_code == 204, att.text

    admitted_parse = await admit_fair_batch(
        app.state.app_session_factory, tenant_ids=[tenant_id], resource_pool="parsing"
    )
    assert len(admitted_parse) >= 1
    for adm in admitted_parse:
        await execute_parse_step(
            app.state.app_session_factory,
            app.state.storage,
            tenant_id=tenant_id,
            step_id=adm.step_id,
            lease_owner="m4-parser",
            enable_ocr=False,
            use_sandbox=False,
        )

    # 3. Create & execute audit run -> awaiting_approval
    run_resp = await client.post(
        f"/api/v1/projects/{project_id}/runs",
        json={"budget_cap_usd": "10.000000", "budget_cap_tokens": 200000},
        headers={**auditor_headers, "Idempotency-Key": f"run-{uuid4().hex}"},
    )
    assert run_resp.status_code == 201, run_resp.text
    run_id = UUID(run_resp.json()["id"])

    admitted_audit = await admit_fair_batch(
        app.state.app_session_factory, tenant_ids=[tenant_id], resource_pool="audit"
    )
    assert len(admitted_audit) == 1
    run_res = await execute_audit_run_step(
        app.state.app_session_factory,
        app.state.storage,
        settings,
        tenant_id=tenant_id,
        step_id=admitted_audit[0].step_id,
        lease_owner="m4-audit-worker",
        auth_session_factory=app.state.auth_session_factory,
    )
    assert run_res["outcome"] == "awaiting_approval"

    # 4. Reviewer approves -> resume -> published immutable JSON report
    q_resp = await client.get("/api/v1/approvals?status=pending", headers=reviewer_headers)
    assert q_resp.status_code == 200, q_resp.text
    matching = [a for a in q_resp.json() if a["run_id"] == str(run_id)]
    assert len(matching) == 1
    approval_id = UUID(matching[0]["approval_id"])

    det = await client.get(f"/api/v1/approvals/{approval_id}", headers=reviewer_headers)
    assert det.status_code == 200, det.text
    digest_hex = det.json()["content_digest_hex"]

    dec = await client.post(
        f"/api/v1/approvals/{approval_id}/decision",
        json={
            "decision": "approve",
            "content_digest_hex": digest_hex,
            "comment": "Verified certificate validity",
        },
        headers={**reviewer_headers, "Idempotency-Key": f"dec-{uuid4().hex}"},
    )
    assert dec.status_code == 200, dec.text

    dispatched: list[OutboxRecord] = []
    pub_cnt = await publish_pending_outbox(
        app.state.app_session_factory, tenant_id=tenant_id, dispatch_fn=dispatched.append
    )
    assert pub_cnt >= 1
    resume_rec = next(r for r in dispatched if r.event_type == "approval.decision_resume")
    resume_step_id = UUID(str(resume_rec.payload["step_id"]))

    resumed = await execute_audit_resume_step(
        app.state.app_session_factory,
        app.state.storage,
        settings,
        tenant_id=tenant_id,
        step_id=resume_step_id,
        lease_owner="m4-resume-worker",
        auth_session_factory=app.state.auth_session_factory,
    )
    assert resumed["outcome"] == "completed"

    fnd_resp = await client.get(f"/api/v1/runs/{run_id}/findings", headers=auditor_headers)
    assert fnd_resp.status_code == 200
    finding_id = UUID(fnd_resp.json()[0]["finding_id"])

    rep_resp = await client.get(f"/api/v1/runs/{run_id}/reports", headers=auditor_headers)
    assert rep_resp.status_code == 200
    json_report_id = UUID(rep_resp.json()[0]["id"])

    return {
        "project_id": project_id,
        "run_id": run_id,
        "finding_id": finding_id,
        "document_id": doc_id,
        "document_version_id": ver_id,
        "json_report_id": json_report_id,
        "resume_step_id": resume_step_id,
    }


# ---------------------------------------------------------------------------
# 1. CJK PDF Embedding, Excel Formula Injection Defense & 80-Finding Benchmark
# ---------------------------------------------------------------------------


def test_cjk_pdf_extraction_xlsx_formula_defense_and_80_finding_benchmark():
    assert sanitize_excel_cell("=CMD|' /C calc'!A0").startswith("'")
    assert sanitize_excel_cell("+SUM(A1:A2)").startswith("'")
    assert sanitize_excel_cell("  -2+3").startswith("'")
    assert sanitize_excel_cell('@HYPERLINK("http://evil")').startswith("'")
    assert sanitize_excel_cell("ISO-9001 合格") == "ISO-9001 合格"

    findings = []
    for idx in range(1, 81):
        findings.append(
            {
                "checklist_code": f"QMS-{idx:02d}",
                "checklist_title": f"质量体系条款检查项 {idx}",
                "business_verdict": "fail" if idx % 7 == 0 else "pass",
                "retrieval_status": "complete",
                "citation_status": "verified",
                "coverage_status": "coverage_attested",
                "reasoning": "=CMD|' /C calc'!A0 供应商质量体系核验说明"
                if idx == 1
                else f"条款 {idx} 已完成原文核验",
                "recommended_capa": "+SUM(1,2) 请限期补交有效证书" if idx == 1 else "",
                "citations": [
                    {
                        "document_version_id": str(uuid4()),
                        "page_no": 1,
                        "provenance_type": "pdf_text",
                        "verification_status": "verified",
                        "server_excerpt": '@HYPERLINK("http://bad") 证书编号 CERT-2026-9901 有效期至 2027-12-31',
                    }
                ],
            }
        )
    digest_hex = hashlib.sha256(b"m4-benchmark").hexdigest()
    report_doc = {
        "run_id": str(uuid4()),
        "report_revision": 1,
        "approval_decision_id": str(uuid4()),
        "signed_content_digest_sha256": digest_hex,
        "decision": "approve",
        "overall_score": "82.50",
        "risk_tier": "medium",
        "consistency_warnings": [
            {
                "warning_type": "date_conflict",
                "message": "CERT-2026-9901 存在跨文档有效期冲突 (2027-12-31 vs 2025-12-31)",
            }
        ],
        "findings": findings,
    }

    pdf_latencies_ms: list[float] = []
    xlsx_latencies_ms: list[float] = []
    pdf_bytes = b""
    xlsx_bytes = b""
    for _ in range(5):
        t0 = time.perf_counter()
        pdf_bytes, _ = render_audit_report_pdf(
            report_doc,
            project_title="2026 鼎峰精密年度合规审计",
            supplier_name="鼎峰精密科技股份有限公司",
        )
        pdf_latencies_ms.append((time.perf_counter() - t0) * 1000)

        t1 = time.perf_counter()
        xlsx_bytes, _ = render_audit_report_xlsx(
            report_doc,
            project_title="2026 鼎峰精密年度合规审计",
            supplier_name="鼎峰精密科技股份有限公司",
        )
        xlsx_latencies_ms.append((time.perf_counter() - t1) * 1000)

    # Verify PDF text extraction retains Chinese characters + SHA-256 digest
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        full_text = "\n".join(p.extract_text() or "" for p in pdf.pages)
    assert "鼎峰精密科技股份有限公司" in full_text
    assert "跨文档一致性冲突警示" in full_text
    assert digest_hex[:24] in full_text

    # Verify XLSX neutralizes every formula injection payload as pure string cells
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    ws_find = wb["检查项发现明细"]
    assert ws_find["G2"].data_type == "s"
    assert str(ws_find["G2"].value).startswith("'=CMD")
    assert str(ws_find["H2"].value).startswith("'+SUM")
    ws_cit = wb["原文引文溯源"]
    assert ws_cit["F2"].data_type == "s"
    assert str(ws_cit["F2"].value).startswith("'@HYPERLINK")

    print(
        f"\n[M4.1 80-Finding Benchmark] "
        f"PDF p50={statistics.median(pdf_latencies_ms):.1f}ms max={max(pdf_latencies_ms):.1f}ms size={len(pdf_bytes)}B | "
        f"XLSX p50={statistics.median(xlsx_latencies_ms):.1f}ms max={max(xlsx_latencies_ms):.1f}ms size={len(xlsx_bytes)}B"
    )


# ---------------------------------------------------------------------------
# 2. Transactional Authz Guard (M3 #19), 20-Concurrent PDF Stampede,
#    Evidence Revocation, CAPA SoD & Cross-Tenant Isolation, Replay Recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_m4_e2e_authz_guard_reports_capa_and_crash_recovery(tmp_path: Path):
    settings = _load_test_settings(tmp_path)
    app = create_app(settings_override=settings)
    slug_a = f"m4-ta-{uuid4().hex[:6]}"
    slug_b = f"m4-tb-{uuid4().hex[:6]}"

    async with app.router.lifespan_context(app):
        app_factory = app.state.app_session_factory
        auth_factory = app.state.auth_session_factory
        storage = app.state.storage

        tid_a, users_a = await _seed_tenant_users(
            auth_factory,
            tenant_slug=slug_a,
            users=[
                (f"admin-{slug_a}@test.local", "Admin A", "tenant_admin"),
                (f"auditor-{slug_a}@test.local", "Auditor A", "auditor"),
                (f"reviewer-{slug_a}@test.local", "Reviewer A", "reviewer"),
                (f"outsider-{slug_a}@test.local", "Outsider A", "viewer"),
            ],
        )
        await _seed_tenant_users(
            auth_factory,
            tenant_slug=slug_b,
            users=[(f"admin-{slug_b}@test.local", "Admin B", "tenant_admin")],
        )

        # Verify sp_app STILL has zero direct SELECT privilege on auth_session_families
        async with app.state.app_engine.connect() as conn:
            has_priv = await conn.scalar(
                text("SELECT has_table_privilege('sp_app', 'public.auth_session_families', 'SELECT')")
            )
            assert has_priv is False

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:5173") as client:
            admin_h = await _login_headers(client, f"admin-{slug_a}@test.local", slug_a)
            auditor_h = await _login_headers(client, f"auditor-{slug_a}@test.local", slug_a)
            reviewer_h = await _login_headers(client, f"reviewer-{slug_a}@test.local", slug_a)
            outsider_h = await _login_headers(client, f"outsider-{slug_a}@test.local", slug_a)
            tenant_b_h = await _login_headers(client, f"admin-{slug_b}@test.local", slug_b)

            ctx = await _run_full_approved_audit(
                client,
                app,
                settings,
                tenant_id=tid_a,
                admin_headers=admin_h,
                auditor_headers=auditor_h,
                reviewer_headers=reviewer_h,
                auditor_uid=users_a["auditor"],
                reviewer_uid=users_a["reviewer"],
            )
            project_id = ctx["project_id"]
            run_id = ctx["run_id"]
            finding_id = ctx["finding_id"]
            doc_ver_id = ctx["document_version_id"]
            json_report_id = ctx["json_report_id"]
            resume_step_id = ctx["resume_step_id"]

            # --- A. 20-Concurrent PDF Export Stampede -> exactly 1 logical published PDF row ---
            results = await asyncio.gather(
                *[
                    export_run_report(
                        app_factory,
                        storage,
                        tenant_id=tid_a,
                        run_id=run_id,
                        actor_user_id=users_a["auditor"],
                        actor_role="auditor",
                        is_api_key=False,
                        expected_authz_version=1,
                        session_family_id=None,
                        fmt="pdf",
                        report_revision=1,
                        request_id=f"stampede-{i}",
                    )
                    for i in range(20)
                ]
            )
            pdf_ids = {r.id for r in results}
            pdf_shas = {r.content_sha256_hex for r in results}
            assert len(pdf_ids) == 1
            assert len(pdf_shas) == 1
            pdf_report_id = next(iter(pdf_ids))

            # Export XLSX via HTTP route + download PDF/XLSX via HTTP
            xlsx_exp = await client.post(
                f"/api/v1/runs/{run_id}/reports/exports",
                json={"format": "xlsx"},
                headers=auditor_h,
            )
            assert xlsx_exp.status_code == 201, xlsx_exp.text
            xlsx_report_id = xlsx_exp.json()["id"]

            dl_pdf = await client.get(f"/api/v1/reports/{pdf_report_id}/download", headers=auditor_h)
            assert dl_pdf.status_code == 200
            assert dl_pdf.headers["content-type"].startswith("application/pdf")
            assert len(dl_pdf.content) > 1000

            dl_xlsx = await client.get(f"/api/v1/reports/{xlsx_report_id}/download", headers=auditor_h)
            assert dl_xlsx.status_code == 200

            # API key strictly forbidden from downloading report body
            with pytest.raises(HTTPException) as exc_api_dl:
                await download_report(
                    app_factory,
                    storage,
                    tenant_id=tid_a,
                    report_id=pdf_report_id,
                    actor_user_id=users_a["auditor"],
                    actor_role="auditor",
                    is_api_key=True,
                    expected_authz_version=1,
                    session_family_id=None,
                    request_id="apikey-dl",
                )
            assert exc_api_dl.value.status_code == 403

            # Cross-tenant & same-tenant non-project-member blocked from reports
            assert (await client.get(f"/api/v1/runs/{run_id}/reports", headers=tenant_b_h)).status_code == 404
            assert (await client.get(f"/api/v1/runs/{run_id}/reports", headers=outsider_h)).status_code == 403
            assert (await client.get(f"/api/v1/reports/{pdf_report_id}/download", headers=outsider_h)).status_code == 403

            # audit_reports immutability trigger rejects UPDATE/DELETE
            with pytest.raises(DBAPIError):
                async with tenant_transaction(app_factory, tid_a) as sess:
                    await sess.execute(
                        text("UPDATE audit_reports SET filename = 'tampered.pdf' WHERE id = :id"),
                        {"id": pdf_report_id},
                    )

            # --- B. Evidence Revocation refuses original signed report download without mutating bytes ---
            async with tenant_transaction(app_factory, tid_a) as sess:
                await sess.execute(
                    text(
                        """
                        DELETE FROM project_document_versions
                        WHERE tenant_id = :tid AND project_id = :pid AND document_version_id = :vid
                        """
                    ),
                    {"tid": tid_a, "pid": project_id, "vid": doc_ver_id},
                )
            revoked_dl = await client.get(f"/api/v1/reports/{pdf_report_id}/download", headers=auditor_h)
            assert revoked_dl.status_code == 409
            assert revoked_dl.json()["code"] == "EVIDENCE_ACCESS_REVOKED"

            # Re-attach restores download with identical original SHA-256
            reatt = await client.post(
                f"/api/v1/projects/{project_id}/documents/{doc_ver_id}",
                headers=admin_h,
            )
            assert reatt.status_code == 204, reatt.text
            restored_dl = await client.get(f"/api/v1/reports/{pdf_report_id}/download", headers=auditor_h)
            assert restored_dl.status_code == 200
            assert restored_dl.headers["x-report-sha256"] == next(iter(pdf_shas))

            # --- C. CAPA Lifecycle, Frozen Evidence, SoD & Concurrent Double-Close ---
            capa_create = await client.post(
                f"/api/v1/projects/{project_id}/capa",
                json={
                    "run_id": str(run_id),
                    "report_id": str(json_report_id),
                    "finding_id": str(finding_id),
                    "title": "补齐新版 ISO 9001 证书原件",
                    "description": "请在 14 天内提交更新后的认证副本",
                    "severity": "high",
                    "assignee_user_id": str(users_a["auditor"]),
                    "due_date": "2026-12-31",
                },
                headers=reviewer_h,
            )
            assert capa_create.status_code == 201, capa_create.text
            capa_id = UUID(capa_create.json()["id"])

            # Cross-tenant & non-member blocked from CAPA
            assert (await client.get(f"/api/v1/projects/{project_id}/capa", headers=tenant_b_h)).status_code == 404
            assert (await client.get(f"/api/v1/projects/{project_id}/capa", headers=outsider_h)).status_code == 403

            # Assignee submits remediation evidence freezing doc_ver_id
            sub_resp = await client.post(
                f"/api/v1/capa/{capa_id}/submissions",
                json={
                    "summary": "已上传最新年度 ISO 9001 有效证书并完成自查",
                    "evidence_version_ids": [str(doc_ver_id)],
                },
                headers=auditor_h,
            )
            assert sub_resp.status_code == 201, sub_resp.text
            assert sub_resp.json()["status"] == "submitted"
            assert len(sub_resp.json()["submissions"][0]["evidence"]) == 1

            # SoD check: assignee/submitter cannot close
            with pytest.raises(HTTPException) as exc_self_close:
                await review_capa_submission(
                    app_factory,
                    tenant_id=tid_a,
                    capa_id=capa_id,
                    actor_user_id=users_a["auditor"],
                    actor_role="reviewer",
                    is_api_key=False,
                    expected_authz_version=1,
                    session_family_id=None,
                    payload=ReviewCapaRequest(decision="approve", comment="Self close attempt"),
                    request_id="self-close",
                )
            assert exc_self_close.value.status_code in (401, 403)

            # API key blocked from closing CAPA
            with pytest.raises(HTTPException) as exc_apikey_capa:
                await review_capa_submission(
                    app_factory,
                    tenant_id=tid_a,
                    capa_id=capa_id,
                    actor_user_id=users_a["reviewer"],
                    actor_role="reviewer",
                    is_api_key=True,
                    expected_authz_version=1,
                    session_family_id=None,
                    payload=ReviewCapaRequest(decision="approve", comment="API key attempt"),
                    request_id="apikey-close",
                )
            assert exc_apikey_capa.value.status_code == 403

            # Concurrent double-close by independent reviewers -> exactly 1 succeeds (200), 1 fails (409)
            r1, r2 = await asyncio.gather(
                client.post(
                    f"/api/v1/capa/{capa_id}/review",
                    json={"decision": "approve", "comment": "核验冻结佐证充分，同意关闭"},
                    headers=reviewer_h,
                ),
                client.post(
                    f"/api/v1/capa/{capa_id}/review",
                    json={"decision": "approve", "comment": "并发关闭尝试"},
                    headers=admin_h,
                ),
            )
            codes = sorted([r1.status_code, r2.status_code])
            assert codes == [200, 409], f"Expected [200, 409], got {codes}: {r1.text} | {r2.text}"

            # --- D. Transactional Authz Guard (M3 #19): revoked user rejected inside business tx ---
            rev_update = await client.patch(
                f"/api/v1/iam/members/{users_a['reviewer']}",
                json={"role": "viewer"},
                headers=admin_h,
            )
            assert rev_update.status_code == 200
            with pytest.raises(HTTPException) as exc_revoked:
                async with tenant_transaction(app_factory, tid_a) as sess:
                    await assert_live_authz_in_tx(
                        sess,
                        tenant_id=tid_a,
                        user_id=users_a["reviewer"],
                        expected_authz_version=1,
                        session_family_id=None,
                        allowed_roles=("reviewer", "tenant_admin"),
                    )
            assert exc_revoked.value.status_code in (401, 403)

            # --- E. Redelivery / Crash Recovery (5 replay iterations, 0 duplicate issuances) ---
            for idx in range(5):
                await execute_audit_resume_step(
                    app_factory,
                    storage,
                    settings,
                    tenant_id=tid_a,
                    step_id=resume_step_id,
                    lease_owner=f"m4-replay-{idx}",
                    auth_session_factory=auth_factory,
                )

            async with tenant_transaction(app_factory, tid_a) as sess:
                json_count = await sess.scalar(
                    text(
                        """
                        SELECT COUNT(*) FROM audit_reports
                        WHERE tenant_id = :tid AND run_id = :rid AND format = 'json'
                        """
                    ),
                    {"tid": tid_a, "rid": run_id},
                )
                consumed_count = await sess.scalar(
                    text(
                        """
                        SELECT COUNT(*) FROM approval_decisions
                        WHERE tenant_id = :tid AND run_id = :rid AND consumed_at IS NOT NULL
                        """
                    ),
                    {"tid": tid_a, "rid": run_id},
                )
                run_status = await sess.scalar(
                    text("SELECT status FROM audit_runs WHERE tenant_id = :tid AND id = :rid"),
                    {"tid": tid_a, "rid": run_id},
                )
            assert json_count == 1
            assert consumed_count == 1
            assert run_status == "completed"
