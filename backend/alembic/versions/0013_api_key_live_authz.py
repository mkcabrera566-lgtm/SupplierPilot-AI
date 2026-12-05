"""Allow the IAM writer to use the live authorization guard in its write transaction."""

from alembic import op

revision = "0013_api_key_live_authz"
down_revision = "0012_m4_service_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT EXECUTE ON FUNCTION public.sp_assert_live_authz(uuid, uuid, integer, uuid, text[]) TO sp_auth")


def downgrade() -> None:
    op.execute("REVOKE EXECUTE ON FUNCTION public.sp_assert_live_authz(uuid, uuid, integer, uuid, text[]) FROM sp_auth")
