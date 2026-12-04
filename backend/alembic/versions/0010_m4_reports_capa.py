"""M4.1 report export metadata immutability & CAPA lifecycle tables with FORCE RLS.

Revision ID: 0010_m4_reports_capa
Revises: 0009_m4_authz_guard
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op

revision = "0010_m4_reports_capa"
down_revision = "0009_m4_authz_guard"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Extend audit_reports with export provenance & enforce append-only immutability
    op.execute(
        """
        ALTER TABLE audit_reports
            ADD COLUMN IF NOT EXISTS source_report_id uuid NULL,
            ADD COLUMN IF NOT EXISTS signed_digest_sha256 bytea NULL,
            ADD COLUMN IF NOT EXISTS renderer_version text NOT NULL DEFAULT 'sp-report-v1',
            ADD COLUMN IF NOT EXISTS byte_size bigint NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS mime_type text NOT NULL DEFAULT 'application/json',
            ADD COLUMN IF NOT EXISTS filename text NOT NULL DEFAULT 'audit_report.json'
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'fk_audit_reports_source_report'
            ) THEN
                ALTER TABLE audit_reports
                    ADD CONSTRAINT fk_audit_reports_source_report
                    FOREIGN KEY (tenant_id, source_report_id)
                    REFERENCES audit_reports (tenant_id, id)
                    ON DELETE RESTRICT;
            END IF;
        END $$;
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_audit_reports_run_rev_fmt
        ON audit_reports (tenant_id, run_id, report_revision, format)
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION guard_audit_report_immutability()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'audit_reports rows are immutable once published';
        END;
        $$
        """
    )
    op.execute("DROP TRIGGER IF EXISTS trg_audit_reports_immutable ON audit_reports")
    op.execute(
        """
        CREATE TRIGGER trg_audit_reports_immutable
        BEFORE UPDATE OR DELETE ON audit_reports
        FOR EACH ROW EXECUTE FUNCTION guard_audit_report_immutability()
        """
    )
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON audit_reports FROM sp_app")
    op.execute("GRANT SELECT, INSERT ON audit_reports TO sp_app")

    # 2. CAPA Actions (bound to approved report + finding within same tenant & project)
    op.execute(
        """
        CREATE TABLE capa_actions (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            project_id uuid NOT NULL,
            run_id uuid NOT NULL,
            report_id uuid NOT NULL,
            finding_id uuid NOT NULL,
            title text NOT NULL,
            description text NOT NULL DEFAULT '',
            severity text NOT NULL DEFAULT 'medium'
                CHECK (severity IN ('low', 'medium', 'high', 'critical')),
            status text NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'submitted', 'rejected', 'closed')),
            assignee_user_id uuid NOT NULL,
            created_by uuid NOT NULL,
            due_date date NULL,
            latest_submission_id uuid NULL,
            closed_by uuid NULL,
            closed_at timestamptz NULL,
            closure_comment text NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, project_id) REFERENCES audit_projects(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, report_id) REFERENCES audit_reports(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, finding_id) REFERENCES audit_findings(tenant_id, id) ON DELETE RESTRICT,
            CHECK (closed_by IS NULL OR closed_by <> assignee_user_id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX ix_capa_actions_project_status
        ON capa_actions (tenant_id, project_id, status, created_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX ix_capa_actions_run_finding
        ON capa_actions (tenant_id, run_id, finding_id)
        """
    )

    # 3. CAPA Submissions (append-only remediation attempts; DB enforces reviewer <> submitter)
    op.execute(
        """
        CREATE TABLE capa_submissions (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            capa_action_id uuid NOT NULL,
            submission_number integer NOT NULL CHECK (submission_number >= 1),
            submitted_by uuid NOT NULL,
            summary text NOT NULL,
            review_status text NOT NULL DEFAULT 'pending'
                CHECK (review_status IN ('pending', 'approved', 'rejected')),
            reviewed_by uuid NULL,
            reviewed_at timestamptz NULL,
            review_comment text NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, capa_action_id, submission_number),
            FOREIGN KEY (tenant_id, capa_action_id) REFERENCES capa_actions(tenant_id, id) ON DELETE RESTRICT,
            CHECK (reviewed_by IS NULL OR reviewed_by <> submitted_by)
        )
        """
    )
    op.execute(
        """
        ALTER TABLE capa_actions
            ADD CONSTRAINT fk_capa_actions_latest_submission
            FOREIGN KEY (tenant_id, latest_submission_id)
            REFERENCES capa_submissions(tenant_id, id)
            ON DELETE RESTRICT
        """
    )

    # 4. CAPA Submission Evidence (immutable mapping freezing exact document_version_id)
    op.execute(
        """
        CREATE TABLE capa_submission_evidence (
            tenant_id uuid NOT NULL,
            submission_id uuid NOT NULL,
            document_version_id uuid NOT NULL,
            note text NOT NULL DEFAULT '',
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, submission_id, document_version_id),
            FOREIGN KEY (tenant_id, submission_id) REFERENCES capa_submissions(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, document_version_id) REFERENCES document_versions(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    # 5. Apply FORCE RLS & least-privilege grants across all 3 new CAPA tables
    for table_name in ("capa_actions", "capa_submissions", "capa_submission_evidence"):
        op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table_name}_tenant_isolation ON {table_name}
            FOR ALL TO sp_app
            USING (tenant_id = current_setting('app.current_tenant_id', true)::uuid)
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true)::uuid)
            """
        )
        op.execute(f"REVOKE ALL ON {table_name} FROM PUBLIC, sp_auth")

    op.execute("GRANT SELECT, INSERT, UPDATE ON capa_actions TO sp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON capa_submissions TO sp_app")
    op.execute("GRANT SELECT, INSERT ON capa_submission_evidence TO sp_app")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS capa_submission_evidence")
    op.execute("ALTER TABLE capa_actions DROP CONSTRAINT IF EXISTS fk_capa_actions_latest_submission")
    op.execute("DROP TABLE IF EXISTS capa_submissions")
    op.execute("DROP TABLE IF EXISTS capa_actions")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_reports_immutable ON audit_reports")
    op.execute("DROP FUNCTION IF EXISTS guard_audit_report_immutability()")
    op.execute("ALTER TABLE audit_reports DROP CONSTRAINT IF EXISTS fk_audit_reports_source_report")
    op.execute(
        """
        ALTER TABLE audit_reports
            DROP COLUMN IF EXISTS filename,
            DROP COLUMN IF EXISTS mime_type,
            DROP COLUMN IF EXISTS byte_size,
            DROP COLUMN IF EXISTS renderer_version,
            DROP COLUMN IF EXISTS signed_digest_sha256,
            DROP COLUMN IF EXISTS source_report_id
        """
    )
