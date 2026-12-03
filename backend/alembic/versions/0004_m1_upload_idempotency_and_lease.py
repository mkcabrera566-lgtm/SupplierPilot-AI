"""Add tenant-scoped upload idempotency unique index and upload lease timestamp."""

from alembic import op

revision = "0004_m1_upload_idempotency"
down_revision = "0003_m1_readiness_alembic_read"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "ALTER TABLE document_versions ADD COLUMN IF NOT EXISTS upload_lease_until timestamptz"
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS document_versions_tenant_idempotency
        ON document_versions (tenant_id, idempotency_key)
        WHERE idempotency_key IS NOT NULL
        """
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS document_versions_tenant_idempotency")
    op.execute("ALTER TABLE document_versions DROP COLUMN IF EXISTS upload_lease_until")
