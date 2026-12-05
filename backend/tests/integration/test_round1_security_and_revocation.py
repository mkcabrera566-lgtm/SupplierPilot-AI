"""Round 1 security, soft-revocation, cross-project isolation, job authz, and Ask crash regressions."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from reportlab.pdfgen import canvas
from sqlalchemy import text

from app.core.config import Settings
from app.core.db.tenant import auth_transaction, tenant_transaction
from app.core.ids import new_uuid7
from app.core.queue.outbox import OutboxRecord, publish_pending_outbox
from app.core.queue.scheduler import admit_fair_batch
from app.core.security import hash_password
from app.main import create_app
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


async def _seed_users(
    auth_factory,
    *,
    tenant_slug: str,
    users: list[tuple[str, str, str, str]],
) -> tuple[UUID, dict[str, UUID]]:
    """users: list of (key, email, display_name, role)."""
    tenant_id = new_uuid7()
    pw_hash = hash_password("TestPass-R1-2026!")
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
        for key, email, display_name, role in users:
            uid = new_uuid7()
            user_ids[key] = uid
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


async def _login(client: httpx.AsyncClient, email: str, tenant_slug: str) -> dict[str, str]:
    client.cookies.clear()
    origin_h = {"Origin": "http://127.0.0.1:5173"}
    boot = await client.get("/api/v1/auth/csrf-bootstrap", headers=origin_h)
    assert boot.status_code == 200
    csrf = boot.json()["csrf_token"]
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "TestPass-R1-2026!", "tenant_slug": tenant_slug},
        headers={**origin_h, "X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.mark.asyncio
async def test_soft_revocation_api_blocks_reports_and_capa_closure_and_redacts_detail(
    tmp_path: Path,
):
    settings = _load_test_settings(tmp_path)
    app = create_app(settings_override=settings)
    slug = f"r1-rev-{uuid4().hex[:8]}"

    async with app.router.lifespan_context(app):
        auth_factory = app.state.auth_session_factory
        app_factory = app.state.app_session_factory
        tenant_id, uids = await _seed_users(
            auth_factory,
            tenant_slug=slug,
            users=[
                ("admin", f"admin@{slug}.local", "Admin", "tenant_admin"),
                ("auditor", f"auditor@{slug}.local", "Auditor", "auditor"),
                ("outsider", f"outsider@{slug}.local", "Outsider", "auditor"),
                ("reviewer", f"reviewer@{slug}.local", "Reviewer", "reviewer"),
            ],
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            admin_h = await _login(client, f"admin@{slug}.local", slug)
            auditor_h = await _login(client, f"auditor@{slug}.local", slug)
            reviewer_h = await _login(client, f"reviewer@{slug}.local", slug)

            # 1. Setup project with auditor + reviewer (outsider NOT a member)
            sup = (
                await client.post(
                    "/api/v1/suppliers",
                    json={"legal_name": "R1 Precision Co", "tier": "Tier-1", "category": "Machining"},
                    headers=admin_h,
                )
            ).json()
            tpl = (
                await client.post(
                    "/api/v1/templates",
                    json={
                        "name": "R1 QMS Checklist",
                        "version": 1,
                        "standard_code": "ISO-9001",
                        "items": [
                            {
                                "item_code": "QMS-01",
                                "title": "ISO 9001 Certification",
                                "requirement_text": "Verify valid ISO 9001 certificate",
                                "weight": "100.00",
                                "severity_default": "major",
                            }
                        ],
                    },
                    headers=admin_h,
                )
            ).json()
            proj = (
                await client.post(
                    "/api/v1/projects",
                    json={"supplier_id": sup["id"], "template_id": tpl["id"], "title": "R1 Revocation Audit"},
                    headers=admin_h,
                )
            ).json()
            project_id = UUID(proj["id"])
            for uid, role in ((uids["auditor"], "auditor"), (uids["reviewer"], "reviewer")):
                r = await client.put(
                    f"/api/v1/projects/{project_id}/members",
                    json={"user_id": str(uid), "project_role": role},
                    headers=admin_h,
                )
                assert r.status_code == 200

            pdf_bytes = _make_sample_pdf(
                [
                    "ISO 9001:2015 Quality Certificate CERT-R1-8801",
                    "Status: valid and compliant through 2027-12-31",
                ]
            )
            up = (
                await client.post(
                    "/api/v1/documents/upload",
                    files={"file": ("cert_r1.pdf", pdf_bytes, "application/pdf")},
                    data={"title": "R1 Cert", "supplier_id": sup["id"]},
                    headers={**auditor_h, "Idempotency-Key": f"r1-up-{uuid4().hex}"},
                )
            ).json()
            doc_ver_id = UUID(up["version_id"])

            assert (
                await client.post(f"/api/v1/projects/{project_id}/documents/{doc_ver_id}", headers=auditor_h)
            ).status_code == 204
            secondary = await client.post(
                "/api/v1/documents/upload",
                files={
                    "file": (
                        "uncited_register.pdf",
                        _make_sample_pdf(["Register entry CERT-R1-8801", "Recorded date: 2026-01-02"]),
                        "application/pdf",
                    )
                },
                headers=auditor_h,
            )
            assert secondary.status_code == 201, secondary.text
            uncited_vid = secondary.json()["version_id"]
            attach = await client.post(f"/api/v1/projects/{project_id}/documents/{uncited_vid}", headers=auditor_h)
            assert attach.status_code == 204, attach.text

            admitted = await admit_fair_batch(app_factory, tenant_ids=[tenant_id], resource_pool="parsing")
            for adm in admitted:
                await execute_parse_step(
                    app_factory,
                    app.state.storage,
                    tenant_id=tenant_id,
                    step_id=adm.step_id,
                    lease_owner="r1-parser",
                    enable_ocr=False,
                    use_sandbox=False,
                )

            run_resp = await client.post(
                f"/api/v1/projects/{project_id}/runs",
                json={"budget_cap_usd": "10.000000", "budget_cap_tokens": 100000},
                headers={**auditor_h, "Idempotency-Key": f"r1-run-{uuid4().hex}"},
            )
            assert run_resp.status_code == 201, run_resp.text
            run_id = UUID(run_resp.json()["id"])

            admitted_run = await admit_fair_batch(app_factory, tenant_ids=[tenant_id], resource_pool="audit")
            assert len(admitted_run) == 1
            await execute_audit_run_step(
                app_factory,
                app.state.storage,
                settings,
                tenant_id=tenant_id,
                step_id=admitted_run[0].step_id,
                lease_owner="r1-auditor",
                auth_session_factory=auth_factory,
            )

            approvals = (await client.get("/api/v1/approvals?status=pending", headers=reviewer_h)).json()
            ap = next(a for a in approvals if a["run_id"] == str(run_id))
            dec = await client.post(
                f"/api/v1/approvals/{ap['approval_id']}/decision",
                json={"decision": "approve", "content_digest_hex": ap["content_digest_hex"], "comment": "Approved"},
                headers={**reviewer_h, "Idempotency-Key": f"r1-dec-{uuid4().hex}"},
            )
            assert dec.status_code == 200, dec.text

            dispatched: list[OutboxRecord] = []
            pub_cnt = await publish_pending_outbox(
                app_factory, tenant_id=tenant_id, dispatch_fn=dispatched.append
            )
            assert pub_cnt >= 1
            resume_rec = next(r for r in dispatched if r.event_type == "approval.decision_resume")
            resume_step_id = UUID(str(resume_rec.payload["step_id"]))

            resumed = await execute_audit_resume_step(
                app_factory,
                app.state.storage,
                settings,
                tenant_id=tenant_id,
                step_id=resume_step_id,
                lease_owner="r1-resumer",
                auth_session_factory=auth_factory,
            )
            assert resumed["outcome"] == "completed"

            reports = (await client.get(f"/api/v1/runs/{run_id}/reports", headers=auditor_h)).json()
            json_rep = next(r for r in reports if r["format"] == "json")
            pdf_rep = (
                await client.post(
                    f"/api/v1/runs/{run_id}/reports/exports",
                    json={"format": "pdf"},
                    headers=auditor_h,
                )
            ).json()
            xlsx_rep = (
                await client.post(
                    f"/api/v1/runs/{run_id}/reports/exports",
                    json={"format": "xlsx"},
                    headers=auditor_h,
                )
            ).json()
            orig_pdf_dl = await client.get(f"/api/v1/reports/{pdf_rep['id']}/download", headers=auditor_h)
            assert orig_pdf_dl.status_code == 200
            orig_pdf_sha = orig_pdf_dl.headers["x-report-sha256"]

            signed_url = f"/api/v1/reports/{json_rep['id']}/download"
            signed = await client.get(signed_url, headers=auditor_h)
            assert signed.status_code == 200, signed.text
            signed_report = signed.json()
            cited_ids = {
                citation["document_version_id"]
                for finding in signed_report["findings"]
                for citation in finding["citations"]
            }
            assert str(doc_ver_id) in cited_ids and uncited_vid not in cited_ids
            assert any("uncited_register.pdf" in warning for warning in signed_report["consistency_warnings"])

            detail_url = f"/api/v1/runs/{run_id}"
            detail = (await client.get(detail_url, headers=auditor_h)).json()
            assert any("uncited_register.pdf" in warning for warning in detail["consistency_warnings"])
            uncited_doc = next(doc for doc in detail["frozen_manifest"]["documents"] if doc["version_id"] == uncited_vid)

            uncited_link = f"/api/v1/projects/{project_id}/documents/{uncited_vid}"
            assert (await client.delete(uncited_link, headers=admin_h)).status_code == 204
            blocked_download = await client.get(signed_url, headers=auditor_h)
            assert blocked_download.status_code == 409, blocked_download.text
            assert blocked_download.json()["code"] == "EVIDENCE_ACCESS_REVOKED"
            blocked_export = await client.post(
                f"/api/v1/runs/{run_id}/reports/exports", json={"format": "pdf"}, headers=auditor_h
            )
            assert blocked_export.status_code == 409, blocked_export.text
            assert blocked_export.json()["code"] == "EVIDENCE_ACCESS_REVOKED"
            redacted_detail = await client.get(detail_url, headers=auditor_h)
            assert redacted_detail.status_code == 200, redacted_detail.text
            assert redacted_detail.json()["consistency_warnings"] == []
            manifest_docs = redacted_detail.json()["frozen_manifest"]["documents"]
            assert {"redacted": True} in manifest_docs
            assert any(doc.get("version_id") == str(doc_ver_id) for doc in manifest_docs)
            assert "uncited_register.pdf" not in redacted_detail.text
            assert uncited_doc["sha256_hex"] not in redacted_detail.text
            assert (await client.post(uncited_link, headers=admin_h)).status_code == 204

            # 2. Create CAPA: outsider (non-project member) MUST be rejected!
            findings = (await client.get(f"/api/v1/runs/{run_id}/findings", headers=auditor_h)).json()
            finding_id = findings[0]["finding_id"]

            bad_capa = await client.post(
                f"/api/v1/projects/{project_id}/capa",
                json={
                    "run_id": str(run_id),
                    "report_id": json_rep["id"],
                    "finding_id": finding_id,
                    "title": "Assign to non-member",
                    "description": "Should fail",
                    "severity": "high",
                    "assignee_user_id": str(uids["outsider"]),
                },
                headers=reviewer_h,
            )
            assert bad_capa.status_code == 400
            assert "CAPA_ASSIGNEE_NOT_PROJECT_MEMBER" in bad_capa.text

            capa = (
                await client.post(
                    f"/api/v1/projects/{project_id}/capa",
                    json={
                        "run_id": str(run_id),
                        "report_id": json_rep["id"],
                        "finding_id": finding_id,
                        "title": "Remediate QMS-01",
                        "description": "Attach active certificate",
                        "severity": "high",
                        "assignee_user_id": str(uids["auditor"]),
                    },
                    headers=reviewer_h,
                )
            ).json()
            capa_id = capa["id"]

            sub = await client.post(
                f"/api/v1/capa/{capa_id}/submissions",
                json={"summary": "Submitted updated ISO certificate", "evidence_version_ids": [str(doc_ver_id)]},
                headers=auditor_h,
            )
            assert sub.status_code == 201, sub.text

            # 3. Call REAL soft-revocation API (DELETE sets status='revoked', row still exists!)
            rev = await client.delete(
                f"/api/v1/projects/{project_id}/documents/{doc_ver_id}",
                headers=admin_h,
            )
            assert rev.status_code == 204, rev.text

            # Revocation blocks all report formats and cached exports.
            for rep_id in (json_rep["id"], pdf_rep["id"], xlsx_rep["id"]):
                dl = await client.get(f"/api/v1/reports/{rep_id}/download", headers=auditor_h)
                assert dl.status_code == 409, dl.text
                assert dl.json()["code"] == "EVIDENCE_ACCESS_REVOKED"

            exp_blocked = await client.post(
                f"/api/v1/runs/{run_id}/reports/exports",
                json={"format": "pdf"},
                headers=auditor_h,
            )
            assert exp_blocked.status_code == 409
            assert exp_blocked.json()["code"] == "EVIDENCE_ACCESS_REVOKED"

            revoked_findings = await client.get(f"/api/v1/runs/{run_id}/findings", headers=auditor_h)
            assert revoked_findings.status_code == 200, revoked_findings.text
            revoked_citation = next(
                citation
                for finding in revoked_findings.json()
                for citation in finding["citations"]
                if citation["document_version_id"] == str(doc_ver_id)
            )
            assert revoked_citation["redacted"] is True
            assert revoked_citation["server_excerpt"] == ""
            assert revoked_citation["verification_detail"] == {"redacted": True}

            # CAPA detail MUST redact revoked evidence and disallow closure!
            capa_det = (await client.get(f"/api/v1/capa/{capa_id}", headers=reviewer_h)).json()
            assert capa_det["can_current_user_close"] is False
            ev0 = capa_det["submissions"][0]["evidence"][0]
            assert ev0["redacted"] is True
            assert ev0["document_id"] is None
            assert ev0["document_version_id"] is None
            assert ev0["original_filename"] == "[REDACTED]"

            # CAPA approve MUST be blocked with 409 EVIDENCE_ACCESS_REVOKED!
            close_blocked = await client.post(
                f"/api/v1/capa/{capa_id}/review",
                json={"decision": "approve", "comment": "Attempt close on revoked evidence"},
                headers=reviewer_h,
            )
            assert close_blocked.status_code == 409, close_blocked.text
            assert "EVIDENCE_ACCESS_REVOKED" in close_blocked.text

            # CAPA reject MUST still succeed so reviewer can send it back!
            rej = await client.post(
                f"/api/v1/capa/{capa_id}/review",
                json={"decision": "reject", "comment": "Evidence revoked; resubmit active file"},
                headers=reviewer_h,
            )
            assert rej.status_code == 200
            assert rej.json()["status"] == "rejected"

            # Re-submitting revoked evidence MUST be rejected with 400!
            resub_bad = await client.post(
                f"/api/v1/capa/{capa_id}/submissions",
                json={"summary": "Reusing revoked version", "evidence_version_ids": [str(doc_ver_id)]},
                headers=auditor_h,
            )
            assert resub_bad.status_code == 400

            # Re-attaching restores report download with identical SHA-256!
            reatt = await client.post(
                f"/api/v1/projects/{project_id}/documents/{doc_ver_id}",
                headers=admin_h,
            )
            assert reatt.status_code == 204
            restored_dl = await client.get(f"/api/v1/reports/{pdf_rep['id']}/download", headers=auditor_h)
            assert restored_dl.status_code == 200
            assert restored_dl.headers["x-report-sha256"] == orig_pdf_sha


@pytest.mark.asyncio
async def test_same_tenant_cross_project_attach_quick_setup_jobs_and_ask_regression(tmp_path: Path):
    settings = _load_test_settings(tmp_path)
    app = create_app(settings_override=settings)
    slug = f"r1-iso-{uuid4().hex[:8]}"

    async with app.router.lifespan_context(app):
        auth_factory = app.state.auth_session_factory
        app_factory = app.state.app_session_factory
        tenant_id, uids = await _seed_users(
            auth_factory,
            tenant_slug=slug,
            users=[
                ("admin", f"admin@{slug}.local", "Admin", "tenant_admin"),
                ("auditor_a", f"auditor_a@{slug}.local", "Auditor A", "auditor"),
                ("auditor_b", f"auditor_b@{slug}.local", "Auditor B", "auditor"),
                ("reviewer_1", f"rev1@{slug}.local", "Reviewer One", "reviewer"),
                ("reviewer_2", f"rev2@{slug}.local", "Reviewer Two", "reviewer"),
            ],
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            admin_h = await _login(client, f"admin@{slug}.local", slug)
            aud_a_h = await _login(client, f"auditor_a@{slug}.local", slug)
            aud_b_h = await _login(client, f"auditor_b@{slug}.local", slug)
            rev1_h = await _login(client, f"rev1@{slug}.local", slug)
            rev2_h = await _login(client, f"rev2@{slug}.local", slug)

            # 1. quick-setup WITHOUT reviewer_user_id must NOT expose project to any tenant reviewer!
            qs_private = await client.post(
                "/api/v1/projects/quick-setup",
                json={"target_name": "Confidential Vendor A", "project_title": "Private Audit A"},
                headers=aud_a_h,
            )
            assert qs_private.status_code == 201, qs_private.text
            proj_a_id = qs_private.json()["id"]
            sup_a_id = qs_private.json()["supplier_id"]

            assert (await client.get(f"/api/v1/projects/{proj_a_id}", headers=rev1_h)).status_code == 403
            assert (await client.get(f"/api/v1/projects/{proj_a_id}", headers=rev2_h)).status_code == 403

            # 2. reviewer-candidates returns minimal info (no email) and excludes self
            cands = await client.get("/api/v1/projects/reviewer-candidates", headers=aud_a_h)
            assert cands.status_code == 200, cands.text
            cand_list = cands.json()
            cand_ids = {c["user_id"] for c in cand_list}
            assert str(uids["reviewer_1"]) in cand_ids
            assert str(uids["reviewer_2"]) in cand_ids
            assert str(uids["auditor_a"]) not in cand_ids
            assert all("email" not in c for c in cand_list)

            # 3. quick-setup WITH explicit reviewer_user_id grants ONLY that reviewer!
            qs_scoped = await client.post(
                "/api/v1/projects/quick-setup",
                json={
                    "target_name": "Scoped Vendor A2",
                    "project_title": "Scoped Audit A2",
                    "reviewer_user_id": str(uids["reviewer_1"]),
                },
                headers=aud_a_h,
            )
            assert qs_scoped.status_code == 201, qs_scoped.text
            proj_a2_id = qs_scoped.json()["id"]
            assert (await client.get(f"/api/v1/projects/{proj_a2_id}", headers=rev1_h)).status_code == 200
            assert (await client.get(f"/api/v1/projects/{proj_a2_id}", headers=rev2_h)).status_code == 403

            # 4. quick-setup rejects conflicting template_id + custom_items (422) & inactive template (404)
            tpl_resp = await client.post(
                "/api/v1/templates",
                json={
                    "name": "Inactive Template",
                    "version": 1,
                    "standard_code": "OLD-V1",
                    "scoring_rules_version": "rules-v2",
                    "items": [
                        {
                            "item_code": "T-01",
                            "title": "Item 1",
                            "requirement_text": "Check 1",
                            "weight": "100.00",
                        }
                    ],
                },
                headers=admin_h,
            )
            assert tpl_resp.status_code == 201
            tpl_id = tpl_resp.json()["id"]

            bad_mix = await client.post(
                "/api/v1/projects/quick-setup",
                json={
                    "target_name": "Mix Vendor",
                    "project_title": "Mix Audit",
                    "template_id": tpl_id,
                    "custom_items": [{"item_code": "C-1", "title": "Custom", "requirement_text": "Req"}],
                },
                headers=aud_a_h,
            )
            assert bad_mix.status_code == 422

            async with tenant_transaction(app_factory, tenant_id) as sess:
                await sess.execute(
                    text("UPDATE audit_templates SET is_active = false WHERE tenant_id = :tid AND id = :id"),
                    {"tid": tenant_id, "id": UUID(tpl_id)},
                )
            bad_inactive = await client.post(
                "/api/v1/projects/quick-setup",
                json={"target_name": "Inactive Test", "project_title": "Inactive Audit", "template_id": tpl_id},
                headers=aud_a_h,
            )
            assert bad_inactive.status_code == 404

            # 5. Same-tenant cross-project source document attach MUST be blocked (403)!
            pdf_b = _make_sample_pdf(["CONFIDENTIAL CONTRACT B: SECRET-9999"])
            up_b = (
                await client.post(
                    "/api/v1/documents/upload",
                    files={"file": ("secret_b.pdf", pdf_b, "application/pdf")},
                    data={"title": "Secret B"},
                    headers={**aud_b_h, "Idempotency-Key": f"up-b-{uuid4().hex}"},
                )
            ).json()
            ver_b = up_b["version_id"]

            steal_att = await client.post(
                f"/api/v1/projects/{proj_a_id}/documents/{ver_b}",
                headers=aud_a_h,
            )
            assert steal_att.status_code == 403, steal_att.text

            # 6. Upload Doc A, parse, start run -> verify Job authz blocks Auditor B AND Ask works (no AttributeError)!
            pdf_a = _make_sample_pdf(
                [
                    "ISO 9001 Quality Certificate CERT-2026-A100",
                    "Valid until 2027-06-30. Status: compliant.",
                ]
            )
            up_a = (
                await client.post(
                    "/api/v1/documents/upload",
                    files={"file": ("cert_a.pdf", pdf_a, "application/pdf")},
                    data={"title": "Cert A", "supplier_id": sup_a_id},
                    headers={**aud_a_h, "Idempotency-Key": f"up-a-{uuid4().hex}"},
                )
            ).json()
            ver_a = up_a["version_id"]
            assert (
                await client.post(f"/api/v1/projects/{proj_a_id}/documents/{ver_a}", headers=aud_a_h)
            ).status_code == 204

            admitted_p = await admit_fair_batch(app_factory, tenant_ids=[tenant_id], resource_pool="parsing")
            for adm in admitted_p:
                await execute_parse_step(
                    app_factory,
                    app.state.storage,
                    tenant_id=tenant_id,
                    step_id=adm.step_id,
                    lease_owner="r1-parser",
                    enable_ocr=False,
                    use_sandbox=False,
                )

            # Ask endpoint with real hits MUST return 200 (fixes AttributeError on hit.source_type/hit.score)
            ask_resp = await client.post(
                f"/api/v1/projects/{proj_a_id}/ask",
                json={"question": "CERT-2026-A100 有效期"},
                headers=aud_a_h,
            )
            assert ask_resp.status_code == 200, ask_resp.text
            ask_data = ask_resp.json()
            assert len(ask_data["citations"]) >= 1
            assert ask_data["citations"][0]["score"] > 0

            # Start audit run -> Auditor B MUST be blocked from inspecting the run's background job (403)!
            run_a = (
                await client.post(
                    f"/api/v1/projects/{proj_a_id}/runs",
                    json={"budget_cap_usd": "5.000000", "budget_cap_tokens": 50000},
                    headers={**aud_a_h, "Idempotency-Key": f"run-a-{uuid4().hex}"},
                )
            ).json()
            run_job_id = run_a["job_id"]
            assert (await client.get(f"/api/v1/jobs/{run_job_id}", headers=aud_a_h)).status_code == 200
            assert (await client.get(f"/api/v1/jobs/{run_job_id}", headers=aud_b_h)).status_code == 403

            doc_a_id = up_a["document_id"]
            docs_url = "/api/v1/documents"
            listed = await client.get(docs_url, headers=aud_b_h)
            assert listed.status_code == 200, listed.text
            assert {doc["id"] for doc in listed.json()} == {up_b["document_id"]}
            append = await client.post(
                f"{docs_url}/upload",
                files={"file": ("new_cert.pdf", pdf_a, "application/pdf")},
                data={"document_id": doc_a_id},
                headers=aud_b_h,
            )
            assert append.status_code == 403, append.text

            member = await client.put(
                f"/api/v1/projects/{proj_a_id}/members",
                json={"user_id": str(uids["auditor_b"]), "project_role": "auditor"},
                headers=admin_h,
            )
            assert member.status_code == 200, member.text
            attach_url = f"/api/v1/projects/{proj_a_id}/documents/{ver_a}"
            retries = await asyncio.gather(*(client.post(attach_url, headers=aud_b_h) for _ in range(2)))
            assert all(response.status_code == 204 for response in retries)

            private_append = await client.post(
                f"{docs_url}/upload",
                files={"file": ("private_v2.pdf", _make_sample_pdf(["Private revision"]), "application/pdf")},
                data={"document_id": doc_a_id},
                headers=aud_a_h,
            )
            assert private_append.status_code == 201, private_append.text
            ver_a2 = private_append.json()["version_id"]
            for headers, visible_ids in ((aud_b_h, [ver_a]), (aud_a_h, [ver_a2, ver_a])):
                listed = await client.get(docs_url, headers=headers)
                assert listed.status_code == 200, listed.text
                latest = next(doc["latest_version"] for doc in listed.json() if doc["id"] == doc_a_id)
                assert latest["id"] == visible_ids[0]
                detail = await client.get(f"{docs_url}/{doc_a_id}", headers=headers)
                assert detail.status_code == 200, detail.text
                assert [version["id"] for version in detail.json()["versions"]] == visible_ids

            version_url = f"{docs_url}/{doc_a_id}/versions/{ver_a}"
            for suffix in ("content", "parsed-structure"):
                response = await client.get(f"{version_url}/{suffix}", headers=aud_b_h)
                assert response.status_code == 200, response.text

            async with tenant_transaction(app_factory, tenant_id) as sess:
                await sess.execute(
                    text("UPDATE audit_projects SET deleted_at = now() WHERE tenant_id = :tid AND id = :pid"),
                    {"tid": tenant_id, "pid": UUID(proj_a_id)},
                )
            for suffix in ("content", "parsed-structure"):
                response = await client.get(f"{version_url}/{suffix}", headers=aud_b_h)
                assert response.status_code == 403, response.text
            listed = await client.get(docs_url, headers=aud_b_h)
            assert listed.status_code == 200, listed.text
            assert {doc["id"] for doc in listed.json()} == {up_b["document_id"]}
