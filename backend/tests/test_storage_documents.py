"""M1.3 tests: StoragePort, OOXML ZIP-bomb/XXE guard, streaming upload, Range proxy, /health/ready."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapters.storage.local_fs import LocalFSBackend
from app.core.config import Settings
from app.core.ids import new_uuid7
from app.core.readiness import ReadinessChecker
from app.core.security import hash_password
from app.main import create_app
from app.modules.documents.ooxml_guard import DocumentValidationError, validate_uploaded_file
from app.modules.documents.ports.storage import StorageError

ORIGIN = "http://localhost:5173"


def _make_minimal_pdf(body: bytes = b"SupplierPilot Audit Evidence PDF Payload 0123456789") -> bytes:
    return b"%PDF-1.7\n1 0 obj\n(" + body + b")\nendobj\n%%EOF\n"


def _make_ooxml_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_localfs_path_traversal_and_probe(tmp_path: Path):
    backend = LocalFSBackend(tmp_path)
    with pytest.raises(StorageError):
        backend.put_stream("../escape.pdf", io.BytesIO(b"bad"), max_bytes=1024)
    with pytest.raises(StorageError):
        backend.put_stream("/abs/path.pdf", io.BytesIO(b"bad"), max_bytes=1024)

    probe_key = backend.write_probe("challenge-1", b"nonce-xyz")
    assert backend.read_probe(probe_key) == b"nonce-xyz"
    backend.delete(probe_key)


def test_ooxml_guard_blocks_zip_bomb_and_xxe(tmp_path: Path):
    # High compression ratio bomb (~10MB of zeros compressed into ~10KB -> ratio > 100:1)
    bomb_bytes = _make_ooxml_zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "xl/workbook.xml": b"0" * (10 * 1024 * 1024),
        }
    )
    bomb_path = tmp_path / "bomb.xlsx"
    bomb_path.write_bytes(bomb_bytes)
    with pytest.raises(DocumentValidationError, match="compression ratio"):
        validate_uploaded_file(bomb_path, "bomb.xlsx")

    # XXE / DTD declaration blocked
    xxe_bytes = _make_ooxml_zip(
        {
            "[Content_Types].xml": b'<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><Types/>',
            "word/document.xml": b"<w:document/>",
        }
    )
    xxe_path = tmp_path / "xxe.docx"
    xxe_path.write_bytes(xxe_bytes)
    with pytest.raises(DocumentValidationError, match="DTD/ENTITY"):
        validate_uploaded_file(xxe_path, "xxe.docx")

    # Late-offset XXE / DTD declaration after >8KB comment padding MUST still be blocked by full-stream Expat
    late_xxe_bytes = _make_ooxml_zip(
        {
            "[Content_Types].xml": b'<?xml version="1.0"?><!--'
            + b"A" * 8192
            + b'--><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><Types/>',
            "word/document.xml": b"<w:document/>",
        }
    )
    late_xxe_path = tmp_path / "late_xxe.docx"
    late_xxe_path.write_bytes(late_xxe_bytes)
    with pytest.raises(DocumentValidationError, match="DTD/ENTITY"):
        validate_uploaded_file(late_xxe_path, "late_xxe.docx")

    # Valid minimal DOCX accepted
    good_docx = _make_ooxml_zip(
        {
            "[Content_Types].xml": b"<Types/>",
            "word/document.xml": b"<w:document><w:body/></w:document>",
        }
    )
    good_path = tmp_path / "valid.docx"
    good_path.write_bytes(good_docx)
    assert (
        validate_uploaded_file(good_path, "valid.docx")
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )


@pytest_asyncio.fixture
async def doc_env(tmp_path: Path):
    root_env = Path(__file__).resolve().parents[2] / ".env"
    settings = Settings(_env_file=root_env, storage_backend="localfs", storage_local_path=str(tmp_path))
    auth_engine = create_async_engine(settings.auth_db_url, pool_size=2, max_overflow=2)
    app_engine = create_async_engine(settings.app_db_url, pool_size=2, max_overflow=2)
    migrator_engine = create_async_engine(settings.migrator_db_url, pool_size=1, max_overflow=0)

    t1, t2 = new_uuid7(), new_uuid7()
    u1, u2 = new_uuid7(), new_uuid7()
    e1, e2 = f"u1-{uuid4().hex[:8]}@example.test", f"u2-{uuid4().hex[:8]}@example.test"
    pw = "DocTestPass!2026"
    pw_hash = hash_password(pw)

    async with auth_engine.begin() as conn:
        for tid, uid, email, slug in ((t1, u1, e1, f"d1-{uuid4().hex[:6]}"), (t2, u2, e2, f"d2-{uuid4().hex[:6]}")):
            await conn.execute(
                text(
                    "INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type) VALUES (:id, :slug, 'Doc Corp', 'active', 'multi_tenant')"
                ),
                {"id": tid, "slug": slug},
            )
            await conn.execute(
                text(
                    "INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status) VALUES (:id, :email, :pw, 'Auditor', 'active')"
                ),
                {"id": uid, "email": email, "pw": pw_hash},
            )
            await conn.execute(
                text(
                    "INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version) VALUES (:tid, :uid, 'auditor', 'active', 1)"
                ),
                {"tid": tid, "uid": uid},
            )

    app = create_app(settings_override=settings)
    app.state.settings = settings
    app.state.auth_engine = auth_engine
    app.state.auth_session_factory = async_sessionmaker(auth_engine, expire_on_commit=False)
    app.state.app_engine = app_engine
    app.state.app_session_factory = async_sessionmaker(app_engine, expire_on_commit=False)
    app.state.storage = LocalFSBackend(tmp_path)
    app.state.readiness_checker = ReadinessChecker(ttl_seconds=0.0)

    try:
        yield {"app": app, "t1": t1, "t2": t2, "e1": e1, "e2": e2, "pw": pw, "u1": u1, "u2": u2}
    finally:
        async with migrator_engine.begin() as conn:
            for table in ("outbox_events", "job_steps", "background_jobs", "document_versions", "documents"):
                await conn.execute(text(f"DELETE FROM {table} WHERE tenant_id IN (:a, :b)"), {"a": t1, "b": t2})
            await conn.execute(text("DELETE FROM auth_refresh_tokens WHERE tenant_id IN (:a, :b)"), {"a": t1, "b": t2})
            await conn.execute(text("DELETE FROM auth_memberships WHERE tenant_id IN (:a, :b)"), {"a": t1, "b": t2})
            await conn.execute(text("DELETE FROM auth_users WHERE id IN (:a, :b)"), {"a": u1, "b": u2})
            await conn.execute(text("DELETE FROM auth_tenants_directory WHERE id IN (:a, :b)"), {"a": t1, "b": t2})
        await auth_engine.dispose()
        await app_engine.dispose()
        await migrator_engine.dispose()


async def _get_token(client: httpx.AsyncClient, email: str, pw: str) -> str:
    boot = await client.get("/api/v1/auth/csrf-bootstrap", headers={"Origin": ORIGIN})
    resp = await client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-CSRF-Token": boot.json()["csrf_token"]},
        json={"email": email, "password": pw},
    )
    assert resp.status_code == 200
    return resp.json()["access_token"]


async def test_live_readiness_passes_with_pg_redis_and_storage(doc_env):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=doc_env["app"]), base_url="http://testserver"
    ) as client:
        r = await client.get("/health/ready")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "ready"
        assert body["dependencies"]["redis"] == "ok"
        assert body["dependencies"]["storage"] == "ok"
        assert body["dependencies"]["postgres"].startswith("ok (")


async def test_document_upload_range_streaming_idempotency_and_tenant_isolation(doc_env):
    app = doc_env["app"]
    pdf_bytes = _make_minimal_pdf()
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client2,
    ):
        tok1 = await _get_token(client, doc_env["e1"], doc_env["pw"])
        tok2 = await _get_token(client2, doc_env["e2"], doc_env["pw"])

        # Upload PDF with Idempotency-Key
        up = await client.post(
            "/api/v1/documents/upload",
            headers={"Authorization": f"Bearer {tok1}", "Idempotency-Key": "upload-key-1"},
            files={"file": ("iso9001.pdf", pdf_bytes, "application/pdf")},
            data={"title": "ISO 9001 Certificate"},
        )
        assert up.status_code == 201, up.text
        u_data = up.json()
        assert u_data["upload_status"] == "ready"
        assert u_data["byte_size"] == len(pdf_bytes)

        # Idempotency replay returns same version without creating duplicate
        up_replay = await client.post(
            "/api/v1/documents/upload",
            headers={"Authorization": f"Bearer {tok1}", "Idempotency-Key": "upload-key-1"},
            files={"file": ("iso9001.pdf", pdf_bytes, "application/pdf")},
        )
        assert up_replay.status_code == 201
        assert up_replay.json()["version_id"] == u_data["version_id"]

        content_url = f"/api/v1/documents/{u_data['document_id']}/versions/{u_data['version_id']}/content"

        # Full download (200) + nosniff
        full = await client.get(content_url, headers={"Authorization": f"Bearer {tok1}"})
        assert full.status_code == 200
        assert full.content == pdf_bytes
        assert full.headers["x-content-type-options"] == "nosniff"
        etag = full.headers["etag"]

        # Single byte Range (206)
        partial = await client.get(
            content_url, headers={"Authorization": f"Bearer {tok1}", "Range": "bytes=0-7"}
        )
        assert partial.status_code == 206
        assert partial.content == pdf_bytes[:8]
        assert partial.headers["content-range"] == f"bytes 0-7/{len(pdf_bytes)}"

        # Unsatisfiable Range (416)
        bad_range = await client.get(
            content_url, headers={"Authorization": f"Bearer {tok1}", "Range": "bytes=99999-100000"}
        )
        assert bad_range.status_code == 416

        # If-Range mismatch returns full 200
        mismatch = await client.get(
            content_url,
            headers={"Authorization": f"Bearer {tok1}", "Range": "bytes=0-7", "If-Range": '"other-etag"'},
        )
        assert mismatch.status_code == 200
        assert mismatch.content == pdf_bytes
        assert etag != '"other-etag"'

        # Multi-Range explicitly returns full 200 per ADR-004
        multi = await client.get(
            content_url,
            headers={"Authorization": f"Bearer {tok1}", "Range": "bytes=0-3, 4-7"},
        )
        assert multi.status_code == 200
        assert multi.content == pdf_bytes

        # Cross-tenant download MUST fail (404 via RLS)
        cross = await client.get(content_url, headers={"Authorization": f"Bearer {tok2}"})
        assert cross.status_code == 404

        # Fake PDF header rejected (400)
        fake_pdf = await client.post(
            "/api/v1/documents/upload",
            headers={"Authorization": f"Bearer {tok1}"},
            files={"file": ("evil.pdf", b"<html>not a pdf</html>", "application/pdf")},
        )
        assert fake_pdf.status_code == 400

        # Actual-byte overflow rejected with 413
        orig_limit = app.state.settings.max_upload_size_mb
        try:
            app.state.settings.max_upload_size_mb = 1
            oversized = await client.post(
                "/api/v1/documents/upload",
                headers={"Authorization": f"Bearer {tok1}"},
                files={"file": ("huge.pdf", b"%PDF-1.7\n" + b"A" * (1024 * 1024 + 10), "application/pdf")},
            )
            assert oversized.status_code == 413
        finally:
            app.state.settings.max_upload_size_mb = orig_limit
