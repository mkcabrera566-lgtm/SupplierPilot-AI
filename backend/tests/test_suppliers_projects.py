"""M1.4 E2E tests: Suppliers, Audit Templates, Projects checklist snapshot, document linking & RLS."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapters.storage.local_fs import LocalFSBackend
from app.core.config import Settings
from app.core.ids import new_uuid7
from app.core.security import hash_password
from app.main import create_app

ORIGIN = "http://localhost:5173"


@pytest_asyncio.fixture
async def m14_env(tmp_path: Path):
    root_env = Path(__file__).resolve().parents[2] / ".env"
    settings = Settings(
        _env_file=root_env, storage_backend="localfs", storage_local_path=str(tmp_path)
    )
    auth_engine = create_async_engine(settings.auth_db_url, pool_size=2, max_overflow=2)
    app_engine = create_async_engine(settings.app_db_url, pool_size=2, max_overflow=2)
    migrator_engine = create_async_engine(settings.migrator_db_url, pool_size=1, max_overflow=0)

    t1, t2 = new_uuid7(), new_uuid7()
    u1, u2, u1_viewer = new_uuid7(), new_uuid7(), new_uuid7()
    e1 = f"mgr1-{uuid4().hex[:6]}@example.test"
    e2 = f"mgr2-{uuid4().hex[:6]}@example.test"
    e1_viewer = f"viewer1-{uuid4().hex[:6]}@example.test"
    pw = "M14TestPass!2026"
    pw_hash = hash_password(pw)

    async with auth_engine.begin() as conn:
        for tid, uid, email, slug in (
            (t1, u1, e1, f"m14a-{uuid4().hex[:6]}"),
            (t2, u2, e2, f"m14b-{uuid4().hex[:6]}"),
        ):
            await conn.execute(
                text(
                    "INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type) VALUES (:id, :slug, 'M14 Corp', 'active', 'multi_tenant')"
                ),
                {"id": tid, "slug": slug},
            )
            await conn.execute(
                text(
                    "INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status) VALUES (:id, :email, :pw, 'Manager', 'active')"
                ),
                {"id": uid, "email": email, "pw": pw_hash},
            )
            await conn.execute(
                text(
                    "INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version) VALUES (:tid, :uid, 'audit_manager', 'active', 1)"
                ),
                {"tid": tid, "uid": uid},
            )
        await conn.execute(
            text(
                "INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status) VALUES (:id, :email, :pw, 'Viewer', 'active')"
            ),
            {"id": u1_viewer, "email": e1_viewer, "pw": pw_hash},
        )
        await conn.execute(
            text(
                "INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version) VALUES (:tid, :uid, 'viewer', 'active', 1)"
            ),
            {"tid": t1, "uid": u1_viewer},
        )

    app = create_app(settings_override=settings)
    app.state.settings = settings
    app.state.auth_engine = auth_engine
    app.state.auth_session_factory = async_sessionmaker(auth_engine, expire_on_commit=False)
    app.state.app_engine = app_engine
    app.state.app_session_factory = async_sessionmaker(app_engine, expire_on_commit=False)
    app.state.storage = LocalFSBackend(tmp_path)

    try:
        yield {
            "app": app,
            "t1": t1,
            "t2": t2,
            "e1": e1,
            "e2": e2,
            "e1_viewer": e1_viewer,
            "pw": pw,
            "u1": u1,
            "u2": u2,
            "u1_viewer": u1_viewer,
        }
    finally:
        async with migrator_engine.begin() as conn:
            for table in (
                "project_document_versions",
                "project_checklist_items",
                "project_memberships",
                "audit_projects",
                "audit_templates",
                "outbox_events",
                "job_steps",
                "background_jobs",
                "document_versions",
                "documents",
                "suppliers",
            ):
                await conn.execute(
                    text(f"DELETE FROM {table} WHERE tenant_id IN (:a, :b)"), {"a": t1, "b": t2}
                )
            await conn.execute(
                text("DELETE FROM auth_refresh_tokens WHERE tenant_id IN (:a, :b)"),
                {"a": t1, "b": t2},
            )
            await conn.execute(
                text("DELETE FROM auth_memberships WHERE tenant_id IN (:a, :b)"),
                {"a": t1, "b": t2},
            )
            await conn.execute(
                text("DELETE FROM auth_users WHERE id IN (:a, :b, :c)"),
                {"a": u1, "b": u2, "c": u1_viewer},
            )
            await conn.execute(
                text("DELETE FROM auth_tenants_directory WHERE id IN (:a, :b)"),
                {"a": t1, "b": t2},
            )
        await auth_engine.dispose()
        await app_engine.dispose()
        await migrator_engine.dispose()


async def _login(client: httpx.AsyncClient, email: str, pw: str) -> str:
    boot = await client.get("/api/v1/auth/csrf-bootstrap", headers={"Origin": ORIGIN})
    resp = await client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-CSRF-Token": boot.json()["csrf_token"]},
        json={"email": email, "password": pw},
    )
    assert resp.status_code == 200
    return resp.json()["access_token"]


async def test_end_to_end_supplier_template_project_and_document_linking(m14_env):
    app = m14_env["app"]
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c1,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c2,
    ):
        tok1 = await _login(c1, m14_env["e1"], m14_env["pw"])
        tok2 = await _login(c2, m14_env["e2"], m14_env["pw"])
        h1 = {"Authorization": f"Bearer {tok1}"}
        h2 = {"Authorization": f"Bearer {tok2}"}

        # 1. Create supplier
        sup = await c1.post(
            "/api/v1/suppliers",
            headers=h1,
            json={"code": "SUP-001", "legal_name": "Apex Precision Co., Ltd.", "tier": "Tier-1"},
        )
        assert sup.status_code == 201, sup.text
        sup_id = sup.json()["id"]

        # Tenant 2 cannot see Tenant 1's supplier
        assert (await c2.get(f"/api/v1/suppliers/{sup_id}", headers=h2)).status_code == 404

        # 2. Create audit template
        tmpl = await c1.post(
            "/api/v1/templates",
            headers=h1,
            json={
                "name": "ISO 9001 Core",
                "version": 1,
                "standard_code": "ISO-9001:2015",
                "items": [
                    {
                        "item_code": "QMS-8.7",
                        "title": "Nonconforming Output Control",
                        "requirement_text": "Verify documented quarantine and disposition workflow.",
                        "weight": "25.00",
                        "severity_default": "critical",
                        "allow_missing_evidence_fail": True,
                        "required_doc_types": ["sop", "certificate"],
                    }
                ],
            },
        )
        assert tmpl.status_code == 201, tmpl.text
        tmpl_id = tmpl.json()["id"]

        # 3. Create project (clones checklist snapshot)
        proj = await c1.post(
            "/api/v1/projects",
            headers=h1,
            json={
                "supplier_id": sup_id,
                "template_id": tmpl_id,
                "title": "2026 Annual SQE Audit - Apex",
            },
        )
        assert proj.status_code == 201, proj.text
        p_data = proj.json()
        proj_id = p_data["id"]
        assert len(p_data["checklist_items"]) == 1
        assert p_data["checklist_items"][0]["item_code"] == "QMS-8.7"

        # 4. Upload document & attach to project
        up = await c1.post(
            "/api/v1/documents/upload",
            headers=h1,
            files={"file": ("qms.pdf", b"%PDF-1.7\n(ISO 9001 QMS Manual)\n%%EOF\n", "application/pdf")},
            data={"title": "QMS Manual", "supplier_id": sup_id},
        )
        assert up.status_code == 201
        doc_id = up.json()["document_id"]
        ver_id = up.json()["version_id"]

        att = await c1.post(f"/api/v1/projects/{proj_id}/documents/{ver_id}", headers=h1)
        assert att.status_code == 204

        detail = await c1.get(f"/api/v1/projects/{proj_id}", headers=h1)
        assert detail.status_code == 200
        assert len(detail.json()["linked_documents"]) == 1

        # Same-tenant non-member viewer MUST be denied project detail AND document download!
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as c_viewer:
            tok_v = await _login(c_viewer, m14_env["e1_viewer"], m14_env["pw"])
            hv = {"Authorization": f"Bearer {tok_v}"}
            assert (await c_viewer.get(f"/api/v1/projects/{proj_id}", headers=hv)).status_code == 403
            assert (
                await c_viewer.get(
                    f"/api/v1/documents/{doc_id}/versions/{ver_id}/content", headers=hv
                )
            ).status_code == 403

        # Revoke document link from project
        rev = await c1.delete(f"/api/v1/projects/{proj_id}/documents/{ver_id}", headers=h1)
        assert rev.status_code == 204
        detail2 = await c1.get(f"/api/v1/projects/{proj_id}", headers=h1)
        assert detail2.json()["linked_documents"] == []

        # Soft-delete supplier
        dl = await c1.delete(f"/api/v1/suppliers/{sup_id}", headers=h1)
        assert dl.status_code == 204
        assert (await c1.get(f"/api/v1/suppliers/{sup_id}", headers=h1)).status_code == 404
