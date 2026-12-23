"""Exercise governance validation and API-key project scoping through the HTTP API."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.config import Settings
from app.core.db.tenant import auth_transaction
from app.core.ids import new_uuid7
from app.core.security import hash_password
from app.main import create_app


@pytest.mark.asyncio
async def test_round3_governance_egress_validation_and_api_key_project_check(tmp_path: Path):
    settings = Settings(
        _env_file=Path(__file__).resolve().parents[3] / ".env",
        llm_egress_policy="allow_configured",  # Exercise tenant validation below the deployment gate.
        storage_backend="localfs",
        storage_local_path=str(tmp_path / "storage"),
    )
    app = create_app(settings_override=settings)
    slug = f"r3-gov-{uuid4().hex[:8]}"
    email = f"admin@{slug}.com"
    password = "TestPass-R3-2026!"
    tenant_id, user_id = new_uuid7(), new_uuid7()

    async with app.router.lifespan_context(app):
        async with auth_transaction(app.state.auth_session_factory) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type)
                    VALUES (:tid, :slug, 'Round 3 Governance', 'active', 'multi_tenant')
                    """
                ),
                {"tid": tenant_id, "slug": slug},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status)
                    VALUES (:uid, :email, :password_hash, 'Admin', 'active')
                    """
                ),
                {"uid": user_id, "email": email, "password_hash": hash_password(password)},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version)
                    VALUES (:tid, :uid, 'tenant_admin', 'active', 1)
                    """
                ),
                {"tid": tenant_id, "uid": user_id},
            )

        origin = "http://127.0.0.1:5173"
        async with AsyncClient(transport=ASGITransport(app=app), base_url=origin) as client:
            bootstrap = await client.get("/api/v1/auth/csrf-bootstrap", headers={"Origin": origin})
            assert bootstrap.status_code == 200, bootstrap.text
            login = await client.post(
                "/api/v1/auth/login",
                headers={"Origin": origin, "X-CSRF-Token": bootstrap.json()["csrf_token"]},
                json={"tenant_slug": slug, "email": email, "password": password},
            )
            assert login.status_code == 200, login.text
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            invalid_policies = (
                (
                    {
                        "default_provider": "openai",
                        "default_model_version": "gpt-4o-mini",
                        "allowed_providers": ["local_deterministic"],
                        "data_egress_policy": "allow_configured",
                    },
                    "must be included in allowed_providers",
                ),
                (
                    {
                        "default_provider": "openai_compatible",
                        "default_model_version": "sp-mock-llm-v1",
                        "allowed_providers": ["local_deterministic", "openai_compatible"],
                        "data_egress_policy": "allow_configured",
                        "provider_base_urls": {"openai_compatible": ""},
                    },
                    "requires a configured base_url",
                ),
                (
                    {
                        "default_provider": "openai",
                        "default_model_version": "gpt-4o-mini",
                        "allowed_providers": ["local_deterministic", "openai"],
                        "data_egress_policy": "private_network_only",
                    },
                    "requires data_egress_policy='allow_configured'",
                ),
                (
                    {
                        "default_provider": "local_deterministic",
                        "default_model_version": "non-existent-model-xyz",
                        "allowed_providers": ["local_deterministic"],
                        "data_egress_policy": "private_network_only",
                    },
                    "No active pricing snapshot found",
                ),
            )
            for payload, expected_detail in invalid_policies:
                response = await client.put("/api/v1/governance/egress-policy", headers=headers, json=payload)
                assert response.status_code == 400, response.text
                assert expected_detail in response.json()["detail"], response.text

            response = await client.post(
                "/api/v1/iam/api-keys",
                headers=headers,
                json={"name": "Bad Scoped Key", "scopes": ["runs:read"], "project_id": str(uuid4())},
            )
            assert response.status_code == 404, response.text
            assert response.json()["detail"] == "Target audit project not found in tenant"
