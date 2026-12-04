"""M4.2 scoped read-only service principals & API keys hardening (sp_auth domain).

Revision ID: 0012_m4_service_keys
Revises: 0011_m4_model_config
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op

revision = "0012_m4_service_keys"
down_revision = "0011_m4_model_config"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_service_principals (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL REFERENCES auth_tenants_directory(id),
            name text NOT NULL,
            role text NOT NULL DEFAULT 'viewer' CHECK (role IN ('viewer')),
            status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
            created_by uuid NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_auth_service_principals_tenant
        ON auth_service_principals (tenant_id, status)
        """
    )
    op.execute("REVOKE ALL ON auth_service_principals FROM PUBLIC, sp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON auth_service_principals TO sp_auth")

    op.execute(
        """
        ALTER TABLE auth_api_keys
            ADD COLUMN IF NOT EXISTS name text NOT NULL DEFAULT 'Read-Only API Key',
            ADD COLUMN IF NOT EXISTS project_id uuid NULL,
            ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now()
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'fk_auth_api_keys_service_principal'
            ) THEN
                ALTER TABLE auth_api_keys
                    ADD CONSTRAINT fk_auth_api_keys_service_principal
                    FOREIGN KEY (service_principal_id)
                    REFERENCES auth_service_principals(id)
                    ON DELETE RESTRICT;
            END IF;
        END $$;
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_auth_api_keys_tenant_project_active
        ON auth_api_keys (tenant_id, project_id)
        WHERE revoked_at IS NULL
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_auth_api_keys_tenant_project_active")
    op.execute("ALTER TABLE auth_api_keys DROP CONSTRAINT IF EXISTS fk_auth_api_keys_service_principal")
    op.execute(
        """
        ALTER TABLE auth_api_keys
            DROP COLUMN IF EXISTS created_at,
            DROP COLUMN IF EXISTS project_id,
            DROP COLUMN IF EXISTS name
        """
    )
    op.execute("DROP TABLE IF EXISTS auth_service_principals")
