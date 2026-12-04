"""M3 Hardening: SoD exception grants, immutable approval packages, strict decision grants, quotas & sequences."""

from alembic import op

revision = "0007_m3_hardening"
down_revision = "0006_m3_audit_hitl_budget"
branch_labels = None
depends_on = None

PREDICATE = (
    "NULLIF(current_setting('app.current_tenant_id', true), '') IS NOT NULL "
    "AND tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"
)


def upgrade() -> None:
    # 1. Tenant budget request, concurrency, and embedding quotas (Finding #24)
    op.execute(
        """
        ALTER TABLE tenant_budgets
            ADD COLUMN IF NOT EXISTS max_requests_per_period integer NOT NULL DEFAULT 10000 CHECK (max_requests_per_period > 0),
            ADD COLUMN IF NOT EXISTS used_requests integer NOT NULL DEFAULT 0 CHECK (used_requests >= 0),
            ADD COLUMN IF NOT EXISTS max_concurrent_llm_calls integer NOT NULL DEFAULT 10 CHECK (max_concurrent_llm_calls > 0),
            ADD COLUMN IF NOT EXISTS active_llm_calls integer NOT NULL DEFAULT 0 CHECK (active_llm_calls >= 0),
            ADD COLUMN IF NOT EXISTS used_embedding_tokens bigint NOT NULL DEFAULT 0 CHECK (used_embedding_tokens >= 0)
        """
    )

    # 2. Audit runs: atomic SSE sequence counter, pre-gate editors, idempotency binding, consistency warnings, active request (Findings #2, #3, #19, #21, #22, #25)
    op.execute(
        """
        ALTER TABLE audit_runs
            ADD COLUMN IF NOT EXISTS last_event_seq bigint NOT NULL DEFAULT 0 CHECK (last_event_seq >= 0),
            ADD COLUMN IF NOT EXISTS substantive_editors_json jsonb NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN IF NOT EXISTS consistency_warnings_json jsonb NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN IF NOT EXISTS current_approval_request_id uuid,
            ADD COLUMN IF NOT EXISTS request_hash text
        """
    )
    # Backfill last_event_seq from existing run_stream_events
    op.execute(
        """
        UPDATE audit_runs r
        SET last_event_seq = COALESCE((
            SELECT MAX(e.seq) FROM run_stream_events e
            WHERE e.tenant_id = r.tenant_id AND e.run_id = r.id
        ), 0)
        """
    )

    # 3. Checklist evaluations: pre-I/O attempt dispatch tracking (Finding #7)
    op.execute(
        """
        ALTER TABLE checklist_evaluations
            ADD COLUMN IF NOT EXISTS active_attempt_id uuid,
            ADD COLUMN IF NOT EXISTS attempt_dispatch_state text NOT NULL DEFAULT 'none'
                CHECK (attempt_dispatch_state IN ('none', 'reserved', 'dispatched', 'settled', 'failed_before_dispatch'))
        """
    )

    # 4. Audit findings: OCR visual review confirmation + clickable missing-evidence attestation provenance (Findings #11, #12)
    op.execute(
        """
        ALTER TABLE audit_findings
            ADD COLUMN IF NOT EXISTS attestation_id uuid,
            ADD COLUMN IF NOT EXISTS visual_review_confirmed_by uuid,
            ADD COLUMN IF NOT EXISTS visual_review_confirmed_at timestamptz,
            ADD COLUMN IF NOT EXISTS visual_review_crop_ref jsonb
        """
    )

    # 5. Missing evidence attestations: bind to evaluation_revision, required doc types & search review summary (Finding #11)
    op.execute(
        """
        ALTER TABLE missing_evidence_attestations
            ADD COLUMN IF NOT EXISTS evaluation_revision integer NOT NULL DEFAULT 1,
            ADD COLUMN IF NOT EXISTS required_doc_types text[] NOT NULL DEFAULT ARRAY[]::text[],
            ADD COLUMN IF NOT EXISTS search_review_summary text NOT NULL DEFAULT ''
        """
    )

    # 6. Approval requests: immutable frozen package snapshot, visual confirmations & supersession links (Findings #2, #12)
    op.execute(
        """
        ALTER TABLE approval_requests
            ADD COLUMN IF NOT EXISTS package_snapshot_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN IF NOT EXISTS visual_confirmations_json jsonb NOT NULL DEFAULT '[]'::jsonb,
            ADD COLUMN IF NOT EXISTS superseded_by_request_id uuid,
            ADD COLUMN IF NOT EXISTS invalidated_reason text
        """
    )

    # 7. Approval decisions: request_hash for strict idempotency + strict column-level UPDATE & trigger (Findings #21, #23)
    op.execute(
        """
        ALTER TABLE approval_decisions
            ADD COLUMN IF NOT EXISTS request_hash text
        """
    )
    op.execute("REVOKE UPDATE ON approval_decisions FROM sp_app")
    op.execute("GRANT UPDATE (consumed_at) ON approval_decisions TO sp_app")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION guard_approval_decision_immutability() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'approval_decisions are append-only';
            END IF;
            IF OLD.consumed_at IS NOT NULL
               OR NEW.consumed_at IS NULL
               OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
               OR NEW.id IS DISTINCT FROM OLD.id
               OR NEW.approval_request_id IS DISTINCT FROM OLD.approval_request_id
               OR NEW.run_id IS DISTINCT FROM OLD.run_id
               OR NEW.gate_revision IS DISTINCT FROM OLD.gate_revision
               OR NEW.decision IS DISTINCT FROM OLD.decision
               OR NEW.decided_by IS DISTINCT FROM OLD.decided_by
               OR NEW.sod_policy_version IS DISTINCT FROM OLD.sod_policy_version
               OR NEW.sod_exception_ref IS DISTINCT FROM OLD.sod_exception_ref
               OR NEW.edits_json IS DISTINCT FROM OLD.edits_json
               OR NEW.comment IS DISTINCT FROM OLD.comment
               OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
               OR NEW.request_hash IS DISTINCT FROM OLD.request_hash
               OR NEW.decided_at IS DISTINCT FROM OLD.decided_at THEN
                RAISE EXCEPTION 'approval_decisions are immutable except one-time consumed_at mark';
            END IF;
            RETURN NEW;
        END $$
        """
    )

    # 8. Independent SoD Exception Grants table with FORCE RLS (Finding #1)
    op.execute(
        """
        CREATE TABLE sod_exception_grants (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            run_id uuid NOT NULL,
            gate_revision integer NOT NULL,
            content_digest_sha256 bytea NOT NULL,
            grantee_user_id uuid NOT NULL,
            granted_by_user_id uuid NOT NULL,
            reason text NOT NULL,
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            used_by_decision_id uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            CHECK (granted_by_user_id <> grantee_user_id),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute("ALTER TABLE sod_exception_grants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE sod_exception_grants FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY sod_exception_grants_tenant_isolation ON sod_exception_grants "
        f"FOR ALL TO sp_app USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )
    op.execute("REVOKE ALL ON sod_exception_grants FROM PUBLIC, sp_app, sp_auth")
    op.execute("GRANT SELECT, INSERT, UPDATE ON sod_exception_grants TO sp_app")
    op.execute(
        "CREATE INDEX sod_exception_grants_lookup ON sod_exception_grants (tenant_id, run_id, gate_revision, grantee_user_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS sod_exception_grants CASCADE")
    op.execute("GRANT UPDATE ON approval_decisions TO sp_app")
    op.execute("ALTER TABLE approval_decisions DROP COLUMN IF EXISTS request_hash")
    op.execute(
        """
        ALTER TABLE approval_requests
            DROP COLUMN IF EXISTS package_snapshot_json,
            DROP COLUMN IF EXISTS visual_confirmations_json,
            DROP COLUMN IF EXISTS superseded_by_request_id,
            DROP COLUMN IF EXISTS invalidated_reason
        """
    )
    op.execute(
        """
        ALTER TABLE missing_evidence_attestations
            DROP COLUMN IF EXISTS evaluation_revision,
            DROP COLUMN IF EXISTS required_doc_types,
            DROP COLUMN IF EXISTS search_review_summary
        """
    )
    op.execute(
        """
        ALTER TABLE audit_findings
            DROP COLUMN IF EXISTS attestation_id,
            DROP COLUMN IF EXISTS visual_review_confirmed_by,
            DROP COLUMN IF EXISTS visual_review_confirmed_at,
            DROP COLUMN IF EXISTS visual_review_crop_ref
        """
    )
    op.execute(
        """
        ALTER TABLE checklist_evaluations
            DROP COLUMN IF EXISTS active_attempt_id,
            DROP COLUMN IF EXISTS attempt_dispatch_state
        """
    )
    op.execute(
        """
        ALTER TABLE audit_runs
            DROP COLUMN IF EXISTS last_event_seq,
            DROP COLUMN IF EXISTS substantive_editors_json,
            DROP COLUMN IF EXISTS consistency_warnings_json,
            DROP COLUMN IF EXISTS current_approval_request_id,
            DROP COLUMN IF EXISTS request_hash
        """
    )
    op.execute(
        """
        ALTER TABLE tenant_budgets
            DROP COLUMN IF EXISTS max_requests_per_period,
            DROP COLUMN IF EXISTS used_requests,
            DROP COLUMN IF EXISTS max_concurrent_llm_calls,
            DROP COLUMN IF EXISTS active_llm_calls,
            DROP COLUMN IF EXISTS used_embedding_tokens
        """
    )
