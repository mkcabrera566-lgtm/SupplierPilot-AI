"""Allow anonymous pre-login CSRF sessions and store separate CSRF token hash."""

from alembic import op

revision = "0002_m1_anonymous_csrf_sessions"
down_revision = "0001_m1_foundation"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE auth_csrf_sessions ALTER COLUMN tenant_id DROP NOT NULL")
    op.execute("ALTER TABLE auth_csrf_sessions ALTER COLUMN user_id DROP NOT NULL")
    op.execute(
        "ALTER TABLE auth_csrf_sessions ADD COLUMN IF NOT EXISTS csrf_token_sha256 bytea NOT NULL DEFAULT '\\x00'::bytea"
    )
    op.execute("ALTER TABLE auth_csrf_sessions ALTER COLUMN csrf_token_sha256 DROP DEFAULT")
    op.execute("ALTER TABLE auth_csrf_sessions ADD COLUMN IF NOT EXISTS consumed_at timestamptz")
    op.execute(
        "CREATE INDEX IF NOT EXISTS auth_csrf_sessions_expires ON auth_csrf_sessions (expires_at)"
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS auth_csrf_sessions_expires")
    op.execute("ALTER TABLE auth_csrf_sessions DROP COLUMN IF EXISTS consumed_at")
    op.execute("ALTER TABLE auth_csrf_sessions DROP COLUMN IF EXISTS csrf_token_sha256")
    op.execute("DELETE FROM auth_csrf_sessions WHERE tenant_id IS NULL OR user_id IS NULL")
    op.execute("ALTER TABLE auth_csrf_sessions ALTER COLUMN user_id SET NOT NULL")
    op.execute("ALTER TABLE auth_csrf_sessions ALTER COLUMN tenant_id SET NOT NULL")
