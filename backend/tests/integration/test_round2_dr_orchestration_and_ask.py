"""Round 2 tests: AEAD backup crypto, upload replay job_id, run readiness gate, and honest Ask extraction."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from reportlab.pdfgen import canvas
from sqlalchemy import text

from app.core.config import Settings
from app.core.db.tenant import auth_transaction
from app.core.evidence_extract import (
    detect_date_role_conflicts,
    extract_date_facts,
    extract_risk_signals,
)
from app.core.ids import new_uuid7
from app.core.queue.scheduler import admit_fair_batch
from app.core.security import hash_password
from app.main import create_app
from app.worker.pipeline import execute_parse_step


def _load_test_settings(tmp_path: Path) -> Settings:
    env_path = Path(__file__).resolve().parents[3] / ".env"
    base = Settings(_env_file=env_path)
    return base.model_copy(
        update={"storage_backend": "localfs", "storage_local_path": str(tmp_path / "storage")}
    )


def _make_pdf(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(595, 842))
    y = 780
    for line in lines:
        c.drawString(48, y, line)
        y -= 20
    c.showPage()
    c.save()
    return buf.getvalue()


def test_backup_crypto_aead_roundtrip_and_tamper_rejection(tmp_path: Path):
    script = Path(__file__).resolve().parents[3] / "infra" / "scripts" / "backup_crypto.py"
    plain = tmp_path / "archive.tar.gz"
    enc = tmp_path / "archive.spbak"
    dec = tmp_path / "decrypted.tar.gz"
    payload = b"SupplierPilot AI AEAD Backup Verification Bytes " * 1024
    plain.write_bytes(payload)

    env = {**os.environ, "BACKUP_PASSPHRASE": "Strong-Drill-Pass-2026!", "BACKUP_KDF_ITERATIONS": "100000"}
    res_enc = subprocess.run([sys.executable, str(script), "encrypt", str(plain), str(enc)], check=False, env=env, capture_output=True, text=True)
    assert res_enc.returncode == 0, res_enc.stderr
    assert enc.read_bytes()[:5] == b"SPBK1"

    rejected_archive = tmp_path / "out-of-range.spbak"
    excessive_iterations = subprocess.run(
        [sys.executable, str(script), "encrypt", str(plain), str(rejected_archive)],
        check=False,
        env={**env, "BACKUP_KDF_ITERATIONS": "5000001"},
        capture_output=True,
        text=True,
    )
    assert excessive_iterations.returncode == 1
    assert "BACKUP_KDF_ITERATIONS must be between 100000 and 5000000" in excessive_iterations.stderr
    assert not rejected_archive.exists()

    # Correct passphrase decrypts identically
    res_dec = subprocess.run([sys.executable, str(script), "decrypt", str(enc), str(dec)], check=False, env=env, capture_output=True, text=True)
    assert res_dec.returncode == 0, res_dec.stderr
    assert dec.read_bytes() == payload

    # Wrong passphrase MUST fail
    bad_env = {**env, "BACKUP_PASSPHRASE": "Wrong-Passphrase!"}
    res_wrong = subprocess.run([sys.executable, str(script), "decrypt", str(enc), str(tmp_path / "bad1")], check=False, env=bad_env, capture_output=True, text=True)
    assert res_wrong.returncode != 0

    # Tampered ciphertext byte MUST fail AEAD tag check
    tampered = bytearray(enc.read_bytes())
    tampered[-10] ^= 0xFF
    tampered_path = tmp_path / "tampered.spbak"
    tampered_path.write_bytes(bytes(tampered))
    res_tamper = subprocess.run([sys.executable, str(script), "decrypt", str(tampered_path), str(tmp_path / "bad2")], check=False, env=env, capture_output=True, text=True)
    assert res_tamper.returncode != 0

    # Legacy OpenSSL CBC magic ("Salted__") MUST be rejected
    cbc_fake = tmp_path / "legacy.enc"
    cbc_fake.write_bytes(b"Salted__" + b"\x00" * 64)
    res_cbc = subprocess.run([sys.executable, str(script), "decrypt", str(cbc_fake), str(tmp_path / "bad3")], check=False, env=env, capture_output=True, text=True)
    assert res_cbc.returncode != 0


def test_evidence_extract_negation_and_date_roles():
    # Negated phrase '未过期' + distinct issued vs expiry dates -> 0 risk, 0 conflict
    clean_text = "证书编号 CERT-9001-A001，签发日期：2024-12-01，有效期至：2027-11-30，经复审目前未过期且未超标。"
    facts = extract_date_facts(clean_text)
    roles = {f.role for f in facts}
    assert "issued_date" in roles
    assert "expiry_date" in roles
    assert extract_risk_signals(clean_text) == []
    assert detect_date_role_conflicts(facts) == []

    # Same date role (expiry_date) with conflicting values -> flags real conflict
    conflict_text = "主证书有效期至 2027-12-31；附件台账到期日 2026-11-30，存在过期风险。"
    facts2 = extract_date_facts(conflict_text)
    alerts = detect_date_role_conflicts(facts2)
    assert len(alerts) == 1
    assert "2026-11-30" in alerts[0] and "2027-12-31" in alerts[0]
    assert "过期" in extract_risk_signals(conflict_text)


@pytest.mark.asyncio
async def test_upload_replay_returns_job_id_and_run_strict_readiness_gate(tmp_path: Path):
    settings = _load_test_settings(tmp_path)
    app = create_app(settings_override=settings)
    slug = f"r2-orch-{uuid4().hex[:8]}"

    async with app.router.lifespan_context(app):
        tenant_id = new_uuid7()
        uid = new_uuid7()
        pw = "TestPass-R2-2026!"
        async with auth_transaction(app.state.auth_session_factory) as s:
            await s.execute(
                text(
                    "INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type) "
                    "VALUES (:tid, :slug, 'R2 Corp', 'active', 'multi_tenant')"
                ),
                {"tid": tenant_id, "slug": slug},
            )
            await s.execute(
                text(
                    "INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status) "
                    "VALUES (:uid, :em, :pwh, 'R2 Auditor', 'active')"
                ),
                {"uid": uid, "em": f"aud@{slug}.local", "pwh": hash_password(pw)},
            )
            await s.execute(
                text(
                    "INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version) "
                    "VALUES (:tid, :uid, 'auditor', 'active', 1)"
                ),
                {"tid": tenant_id, "uid": uid},
            )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            origin_h = {"Origin": "http://127.0.0.1:5173"}
            csrf = (await client.get("/api/v1/auth/csrf-bootstrap", headers=origin_h)).json()["csrf_token"]
            tok = (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": f"aud@{slug}.local", "password": pw, "tenant_slug": slug},
                    headers={**origin_h, "X-CSRF-Token": csrf},
                )
            ).json()["access_token"]
            headers = {"Authorization": f"Bearer {tok}"}

            proj = (
                await client.post(
                    "/api/v1/projects/quick-setup",
                    json={"target_name": "R2 Supplier", "project_title": "R2 Readiness Audit"},
                    headers=headers,
                )
            ).json()
            proj_id = proj["id"]

            pdf_bytes = _make_pdf(["ISO 9001 Certificate CERT-R2-01", "Valid until 2027-12-31"])
            idem_up = f"r2-up-{uuid4().hex}"
            up1 = (
                await client.post(
                    "/api/v1/documents/upload",
                    files={"file": ("r2.pdf", pdf_bytes, "application/pdf")},
                    data={"title": "R2 PDF"},
                    headers={**headers, "Idempotency-Key": idem_up},
                )
            ).json()
            assert up1["job_id"] is not None

            # Idempotent replay MUST also return the exact same job_id!
            up2 = (
                await client.post(
                    "/api/v1/documents/upload",
                    files={"file": ("r2.pdf", pdf_bytes, "application/pdf")},
                    data={"title": "R2 PDF"},
                    headers={**headers, "Idempotency-Key": idem_up},
                )
            ).json()
            assert up2["version_id"] == up1["version_id"]
            assert up2["job_id"] == up1["job_id"]

            assert (
                await client.post(f"/api/v1/projects/{proj_id}/documents/{up1['version_id']}", headers=headers)
            ).status_code == 204

            # Starting run BEFORE parsing MUST be blocked in strict mode with 409 EVIDENCE_NOT_READY!
            blocked = await client.post(
                f"/api/v1/projects/{proj_id}/runs",
                json={"budget_cap_usd": "10.000000", "budget_cap_tokens": 100000},
                headers={**headers, "Idempotency-Key": f"r2-run-block-{uuid4().hex}"},
            )
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["code"] == "EVIDENCE_NOT_READY"

            # Parse the document, then strict mode succeeds (201)!
            admitted = await admit_fair_batch(app.state.app_session_factory, tenant_ids=[tenant_id], resource_pool="parsing")
            assert len(admitted) == 1
            await execute_parse_step(
                app.state.app_session_factory,
                app.state.storage,
                tenant_id=tenant_id,
                step_id=admitted[0].step_id,
                lease_owner="r2-parser",
                enable_ocr=False,
                use_sandbox=False,
            )

            ok_run = await client.post(
                f"/api/v1/projects/{proj_id}/runs",
                json={"budget_cap_usd": "10.000000", "budget_cap_tokens": 100000},
                headers={**headers, "Idempotency-Key": f"r2-run-ok-{uuid4().hex}"},
            )
            assert ok_run.status_code == 201, ok_run.text
