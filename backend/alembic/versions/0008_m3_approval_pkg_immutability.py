"""M3 Approval Request Package Immutability: column-level grants & trigger guarding signed package snapshots."""

from alembic import op

revision = "0008_m3_pkg_immutability"
down_revision = "0007_m3_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # P0 Finding #2: Protect frozen approval_requests package_snapshot_json & content_digest_sha256 from mutation!
    op.execute("REVOKE UPDATE ON approval_requests FROM sp_app")
    op.execute(
        "GRANT UPDATE (status, expected_checkpoint_id, superseded_by_request_id, invalidated_reason, updated_at) "
        "ON approval_requests TO sp_app"
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION guard_approval_request_package_immutability() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
               OR NEW.id IS DISTINCT FROM OLD.id
               OR NEW.run_id IS DISTINCT FROM OLD.run_id
               OR NEW.gate_revision IS DISTINCT FROM OLD.gate_revision
               OR NEW.content_digest_sha256 IS DISTINCT FROM OLD.content_digest_sha256
               OR NEW.initiator_user_id IS DISTINCT FROM OLD.initiator_user_id
               OR NEW.substantive_editor_ids IS DISTINCT FROM OLD.substantive_editor_ids
               OR NEW.summary_json IS DISTINCT FROM OLD.summary_json
               OR NEW.package_snapshot_json IS DISTINCT FROM OLD.package_snapshot_json
               OR NEW.visual_confirmations_json IS DISTINCT FROM OLD.visual_confirmations_json
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'approval_requests signed package and digest are strictly immutable';
            END IF;
            IF OLD.expected_checkpoint_id IS NOT NULL
               AND NEW.expected_checkpoint_id IS DISTINCT FROM OLD.expected_checkpoint_id THEN
                RAISE EXCEPTION 'approval_requests.expected_checkpoint_id cannot be altered once bound';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_approval_requests_package_immutable
        BEFORE UPDATE ON approval_requests
        FOR EACH ROW EXECUTE FUNCTION guard_approval_request_package_immutability()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_approval_requests_package_immutable ON approval_requests")
    op.execute("DROP FUNCTION IF EXISTS guard_approval_request_package_immutability()")
    op.execute("GRANT UPDATE ON approval_requests TO sp_app")
