"""Local development CLI utilities (strictly gated on DEPLOY_MODE=local)."""

from __future__ import annotations

import asyncio
import os
import secrets
import sys
from pathlib import Path

from sqlalchemy import text

from app.core.config import Settings
from app.core.db.engine import build_engine, build_session_factory
from app.core.db.tenant import auth_transaction
from app.core.ids import new_uuid7
from app.core.security import hash_password

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


async def seed_dev() -> None:
    """Idempotently seed demo-corp tenant and local dev accounts (fixes password mismatch on rerun)."""
    root = Path(__file__).resolve().parents[2]
    env_file = root / ".env"
    settings = Settings(_env_file=env_file if env_file.exists() else ".env")
    if settings.deploy_mode != "local":
        raise SystemExit("seed-dev is strictly forbidden outside DEPLOY_MODE=local")

    explicit_pw = os.environ.get("SEED_DEV_PASSWORD", "").strip()
    generated_pw = explicit_pw or f"Dev-{secrets.token_urlsafe(12)}!"
    pw_hash = hash_password(generated_pw)

    engine = build_engine(settings.auth_db_url, pool_size=2, max_overflow=0)
    factory = build_session_factory(engine)
    created_any_user = False
    updated_existing_pw = False
    try:
        async with auth_transaction(factory) as session:
            tenant_id = await session.scalar(
                text("SELECT id FROM auth_tenants_directory WHERE slug = 'demo-corp'")
            )
            if tenant_id is None:
                tenant_id = new_uuid7()
                await session.execute(
                    text(
                        """
                        INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type)
                        VALUES (:id, 'demo-corp', 'Demo Enterprise Corp', 'active', 'multi_tenant')
                        """
                    ),
                    {"id": tenant_id},
                )

            users = [
                ("admin@demo.local", "Demo Tenant Admin", "tenant_admin"),
                ("auditor@demo.local", "Demo Lead Auditor", "auditor"),
                ("reviewer@demo.local", "Demo Compliance Reviewer", "reviewer"),
            ]
            for email, display_name, role in users:
                uid = await session.scalar(
                    text("SELECT id FROM auth_users WHERE email_normalized = :email"),
                    {"email": email},
                )
                if uid is None:
                    uid = new_uuid7()
                    created_any_user = True
                    await session.execute(
                        text(
                            """
                            INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status)
                            VALUES (:id, :email, :pw, :name, 'active')
                            """
                        ),
                        {"id": uid, "email": email, "pw": pw_hash, "name": display_name},
                    )
                elif explicit_pw:
                    updated_existing_pw = True
                    await session.execute(
                        text("UPDATE auth_users SET password_hash = :pw, status = 'active' WHERE id = :id"),
                        {"id": uid, "pw": pw_hash},
                    )

                exists = await session.scalar(
                    text("SELECT 1 FROM auth_memberships WHERE tenant_id = :tid AND user_id = :uid"),
                    {"tid": tenant_id, "uid": uid},
                )
                if not exists:
                    await session.execute(
                        text(
                            """
                            INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version)
                            VALUES (:tid, :uid, :role, 'active', 1)
                            """
                        ),
                        {"tid": tenant_id, "uid": uid, "role": role},
                    )

        print("Seeded local tenant 'demo-corp' (admin@demo.local / auditor@demo.local / reviewer@demo.local).")
        if explicit_pw:
            action = "reset" if updated_existing_pw else "applied"
            print(f"Explicit SEED_DEV_PASSWORD {action} for all demo-corp accounts.")
        elif created_any_user:
            print(f"Generated dev password for newly created accounts: {generated_pw}")
        else:
            print("All demo-corp accounts already existed; existing passwords preserved (set SEED_DEV_PASSWORD to reset).")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "seed-dev":
        asyncio.run(seed_dev())
    else:
        raise SystemExit("Usage: python -m app.cli seed-dev")
