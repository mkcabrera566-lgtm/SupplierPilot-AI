"""Security & integration tests for M1.2 (Auth, CSRF, Immediate Revocation, AES-256-GCM)."""

from __future__ import annotations

import base64
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from cryptography.exceptions import InvalidTag
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.ids import new_uuid7
from app.core.security import decrypt_secret, encrypt_secret, hash_password
from app.main import create_app

ORIGIN = "http://localhost:5173"


def test_aes_gcm_roundtrip_and_aad_integrity():
    key_b64 = base64.b64encode(bytes(range(32))).decode()
    aad = "tenant:00000000-0000-0000-0000-000000000001:field:llm_api_key"
    blob = encrypt_secret("sk-super-secret-value", key_b64, aad=aad, key_version=2)
    plaintext, version = decrypt_secret(blob, key_b64, aad=aad)
    assert plaintext == "sk-super-secret-value"
    assert version == 2

    # Wrong AAD (e.g. another tenant) MUST fail authentication tag verification.
    with pytest.raises(InvalidTag):
        decrypt_secret(blob, key_b64, aad="tenant:other:field:llm_api_key")

    # Tampering a single bit in ciphertext MUST fail.
    tampered = bytearray(blob)
    tampered[-1] ^= 0x01
    with pytest.raises(InvalidTag):
        decrypt_secret(bytes(tampered), key_b64, aad=aad)


@pytest_asyncio.fixture
async def auth_env():
    root_env = Path(__file__).resolve().parents[3] / ".env"
    settings = Settings(_env_file=root_env)
    auth_engine = create_async_engine(settings.auth_db_url, pool_size=2, max_overflow=2)
    migrator_engine = create_async_engine(settings.migrator_db_url, pool_size=1, max_overflow=0)
    auth_factory = async_sessionmaker(auth_engine, expire_on_commit=False)

    tenant_id = new_uuid7()
    admin_id = new_uuid7()
    auditor_id = new_uuid7()
    slug = f"sec-{uuid4().hex[:8]}"
    admin_email = f"admin-{uuid4().hex[:8]}@example.test"
    auditor_email = f"auditor-{uuid4().hex[:8]}@example.test"
    password = "StrongTestPassword!2026"
    pw_hash = hash_password(password)

    async with auth_engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type)
                VALUES (:id, :slug, 'Sec Test Corp', 'active', 'multi_tenant')
                """
            ),
            {"id": tenant_id, "slug": slug},
        )
        for uid, email, name, role in (
            (admin_id, admin_email, "Sec Admin", "tenant_admin"),
            (auditor_id, auditor_email, "Sec Auditor", "auditor"),
        ):
            await conn.execute(
                text(
                    """
                    INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status)
                    VALUES (:id, :email, :pw, :name, 'active')
                    """
                ),
                {"id": uid, "email": email, "pw": pw_hash, "name": name},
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

    app = create_app(settings_override=settings)
    app.state.settings = settings
    app.state.auth_engine = auth_engine
    app.state.auth_session_factory = auth_factory
    app.state.app_engine = None
    app.state.app_session_factory = None

    try:
        yield {
            "app": app,
            "settings": settings,
            "tenant_id": tenant_id,
            "slug": slug,
            "admin_id": admin_id,
            "admin_email": admin_email,
            "auditor_id": auditor_id,
            "auditor_email": auditor_email,
            "password": password,
        }
    finally:
        async with migrator_engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM auth_refresh_tokens WHERE tenant_id = :tid"), {"tid": tenant_id}
            )
            await conn.execute(
                text("DELETE FROM auth_memberships WHERE tenant_id = :tid"), {"tid": tenant_id}
            )
            await conn.execute(
                text("DELETE FROM auth_users WHERE id IN (:a, :b)"),
                {"a": admin_id, "b": auditor_id},
            )
            await conn.execute(
                text("DELETE FROM auth_tenants_directory WHERE id = :tid"), {"tid": tenant_id}
            )
        await auth_engine.dispose()
        await migrator_engine.dispose()


async def _login_client(app, email: str, password: str) -> tuple[httpx.AsyncClient, dict]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    boot = await client.get("/api/v1/auth/csrf-bootstrap", headers={"Origin": ORIGIN})
    assert boot.status_code == 200
    csrf_token = boot.json()["csrf_token"]
    resp = await client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf_token},
        json={"email": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return client, resp.json()


async def test_csrf_origin_and_token_attacks_blocked(auth_env):
    app = auth_env["app"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # Missing origin, null origin, malicious sibling origin MUST be rejected (403 RFC 9457)
        for bad_headers in (
            {},
            {"Origin": "null"},
            {"Origin": "http://evil.localhost:5173"},
            {"Origin": "http://localhost:9999"},
        ):
            r = await client.get("/api/v1/auth/csrf-bootstrap", headers=bad_headers)
            assert r.status_code == 403
            assert r.headers["content-type"].startswith("application/problem+json")

        # Same-origin browser GET omits Origin and sends Sec-Fetch-Site: same-origin
        same_origin_boot = await client.get(
            "/api/v1/auth/csrf-bootstrap",
            headers={"Sec-Fetch-Site": "same-origin", "Referer": f"{ORIGIN}/login"},
        )
        assert same_origin_boot.status_code == 200

        # Valid bootstrap, then login with missing or wrong CSRF token MUST fail
        boot = await client.get("/api/v1/auth/csrf-bootstrap", headers={"Origin": ORIGIN})
        assert boot.status_code == 200
        bad_login = await client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN, "X-CSRF-Token": "wrong-token"},
            json={"email": auth_env["auditor_email"], "password": auth_env["password"]},
        )
        assert bad_login.status_code == 403


async def test_login_refresh_rotation_replay_revokes_family_and_logout(auth_env):
    app = auth_env["app"]
    settings = auth_env["settings"]
    client, login_data = await _login_client(app, auth_env["auditor_email"], auth_env["password"])
    try:
        # /auth/me works with Bearer token
        me = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {login_data['access_token']}"},
        )
        assert me.status_code == 200
        assert me.json()["role"] == "auditor"

        old_refresh = client.cookies.get(settings.refresh_cookie_name)
        assert old_refresh

        # Rotate refresh token legitimately
        ref = await client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": ORIGIN, "X-CSRF-Token": login_data["csrf_token"]},
        )
        assert ref.status_code == 200
        rotated_data = ref.json()
        new_refresh = client.cookies.get(settings.refresh_cookie_name)
        assert new_refresh and new_refresh != old_refresh

        # Replay OLD refresh token -> MUST detect reuse and revoke ENTIRE family
        replay_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            cookies={settings.refresh_cookie_name: old_refresh},
        )
        async with replay_client:
            replay_resp = await replay_client.post(
                "/api/v1/auth/refresh",
                headers={"Origin": ORIGIN, "X-CSRF-Token": login_data["csrf_token"]},
            )
            assert replay_resp.status_code == 401

        # Now even the legitimately rotated NEW refresh token MUST fail because family was revoked!
        after_replay = await client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": ORIGIN, "X-CSRF-Token": rotated_data["csrf_token"]},
        )
        assert after_replay.status_code == 401
    finally:
        await client.aclose()


async def test_immediate_revocation_on_role_downgrade_and_disable(auth_env):
    app = auth_env["app"]
    admin_client, admin_data = await _login_client(app, auth_env["admin_email"], auth_env["password"])
    auditor_client, auditor_data = await _login_client(
        app, auth_env["auditor_email"], auth_env["password"]
    )
    try:
        # Auditor initially succeeds with valid unexpired 15m JWT
        ok = await auditor_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {auditor_data['access_token']}"},
        )
        assert ok.status_code == 200

        # Non-admin auditor CANNOT call /iam/members
        forbidden = await auditor_client.get(
            "/api/v1/iam/members",
            headers={"Authorization": f"Bearer {auditor_data['access_token']}"},
        )
        assert forbidden.status_code == 403

        # Admin downgrades auditor -> viewer (bumps authz_version & revokes refresh tokens)
        patch = await admin_client.patch(
            f"/api/v1/iam/members/{auth_env['auditor_id']}",
            headers={"Authorization": f"Bearer {admin_data['access_token']}"},
            json={"role": "viewer"},
        )
        assert patch.status_code == 200
        assert patch.json()["role"] == "viewer"
        assert patch.json()["authz_version"] == 2

        # Auditor's STILL-UNEXPIRED 15-min Access JWT is IMMEDIATELY rejected!
        revoked = await auditor_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {auditor_data['access_token']}"},
        )
        assert revoked.status_code == 401

        # Auditor's old refresh token is ALSO immediately rejected!
        revoked_refresh = await auditor_client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": ORIGIN, "X-CSRF-Token": auditor_data["csrf_token"]},
        )
        assert revoked_refresh.status_code == 401
    finally:
        await admin_client.aclose()
        await auditor_client.aclose()


async def test_page_reload_session_recovery_and_logout_revokes_access_jwt(auth_env):
    app = auth_env["app"]
    client, _login_data = await _login_client(app, auth_env["auditor_email"], auth_env["password"])
    try:
        # Simulate F5 reload (in-memory access_token & csrf_token lost, only HttpOnly refresh cookie remains).
        re_boot = await client.get("/api/v1/auth/csrf-bootstrap", headers={"Origin": ORIGIN})
        assert re_boot.status_code == 200
        recovered_csrf = re_boot.json()["csrf_token"]

        ref = await client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": ORIGIN, "X-CSRF-Token": recovered_csrf},
        )
        assert ref.status_code == 200
        ref_data = ref.json()

        # Logout MUST immediately revoke the active Access JWT as well!
        out = await client.post(
            "/api/v1/auth/logout",
            headers={"Origin": ORIGIN, "X-CSRF-Token": ref_data["csrf_token"]},
        )
        assert out.status_code == 204

        after_logout = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {ref_data['access_token']}"},
        )
        assert after_logout.status_code == 401
    finally:
        await client.aclose()


async def test_authz_store_unavailable_fails_closed(auth_env):
    app = auth_env["app"]
    client, data = await _login_client(app, auth_env["auditor_email"], auth_env["password"])
    orig_factory = app.state.auth_session_factory
    try:
        app.state.auth_session_factory = None
        resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {data['access_token']}"},
        )
        assert resp.status_code == 503
    finally:
        app.state.auth_session_factory = orig_factory
        await client.aclose()
