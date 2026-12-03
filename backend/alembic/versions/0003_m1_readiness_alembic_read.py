"""Grant read-only SELECT on alembic_version to sp_app for /health/ready compatibility check."""

from alembic import op

revision = "0003_m1_readiness_alembic_read"
down_revision = "0002_m1_anonymous_csrf_sessions"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("GRANT SELECT ON alembic_version TO sp_app")


def downgrade():
    op.execute("REVOKE SELECT ON alembic_version FROM sp_app")
