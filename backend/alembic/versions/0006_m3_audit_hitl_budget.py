"""M3 audit runs, evaluations, findings, citations, HITL approvals, budget ledger, and langgraph RLS schema."""

from alembic import op

revision = "0006_m3_audit_hitl_budget"
down_revision = "0005_m2_parsing_rag_queue"
branch_labels = None
depends_on = None

PREDICATE = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"

PRICE_LOCAL_ID = "01900000-0000-7000-8000-000000002001"
PRICE_OPENAI_MINI_ID = "01900000-0000-7000-8000-000000002002"
PRICE_ANTHROPIC_SONNET_ID = "01900000-0000-7000-8000-000000002003"
PRICE_GEMINI_PRO_ID = "01900000-0000-7000-8000-000000002004"
PRICE_COMPAT_LOCAL_ID = "01900000-0000-7000-8000-000000002005"


def upgrade():
    # 1. Global append-only model_pricing table (ADR-009)
    op.execute(
        """
        CREATE TABLE model_pricing (
            id uuid PRIMARY KEY,
            provider text NOT NULL,
            model_version text NOT NULL,
            region text NOT NULL DEFAULT 'global',
            tier text NOT NULL DEFAULT 'balanced',
            currency text NOT NULL DEFAULT 'USD',
            pricing_json jsonb NOT NULL,
            effective_from timestamptz NOT NULL DEFAULT now(),
            effective_to timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE FUNCTION reject_immutable_ledger_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'immutable pricing/decision ledger cannot be mutated';
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER model_pricing_immutable
        BEFORE UPDATE OR DELETE ON model_pricing
        FOR EACH ROW EXECUTE FUNCTION reject_immutable_ledger_mutation()
        """
    )
    op.execute(
        """
        CREATE TRIGGER model_pricing_no_truncate
        BEFORE TRUNCATE ON model_pricing
        FOR EACH STATEMENT EXECUTE FUNCTION reject_immutable_ledger_mutation()
        """
    )
    op.execute("REVOKE ALL ON model_pricing FROM PUBLIC, sp_app, sp_auth")
    op.execute("GRANT SELECT ON model_pricing TO sp_app")
    op.execute(
        """
        CREATE INDEX model_pricing_lookup
        ON model_pricing (provider, model_version, effective_from DESC)
        """
    )

    # Seed immutable initial pricing snapshots (USD per 1M tokens)
    op.execute(
        f"""
        INSERT INTO model_pricing (id, provider, model_version, region, tier, currency, pricing_json, effective_from)
        VALUES
        ('{PRICE_LOCAL_ID}', 'local_deterministic', 'sp-audit-rules-v1', 'local', 'fast', 'USD',
         '{{"input_per_1m": 0.0, "output_per_1m": 0.0, "cache_write_per_1m": 0.0, "cache_read_per_1m": 0.0, "reasoning_per_1m": 0.0, "zero_cost_local": true}}'::jsonb,
         now()),
        ('{PRICE_OPENAI_MINI_ID}', 'openai', 'gpt-4o-mini', 'global', 'balanced', 'USD',
         '{{"input_per_1m": 0.15, "output_per_1m": 0.60, "cache_write_per_1m": 0.15, "cache_read_per_1m": 0.075, "reasoning_per_1m": 0.60}}'::jsonb,
         now()),
        ('{PRICE_ANTHROPIC_SONNET_ID}', 'anthropic', 'claude-3-5-sonnet-latest', 'global', 'reasoning', 'USD',
         '{{"input_per_1m": 3.00, "output_per_1m": 15.00, "cache_write_per_1m": 3.75, "cache_read_per_1m": 0.30, "reasoning_per_1m": 15.00}}'::jsonb,
         now()),
        ('{PRICE_GEMINI_PRO_ID}', 'google', 'gemini-2.5-pro', 'global', 'reasoning', 'USD',
         '{{"input_per_1m": 1.25, "output_per_1m": 10.00, "cache_write_per_1m": 1.25, "cache_read_per_1m": 0.31, "reasoning_per_1m": 10.00}}'::jsonb,
         now()),
        ('{PRICE_COMPAT_LOCAL_ID}', 'openai_compatible', 'local-vllm', 'private', 'balanced', 'USD',
         '{{"input_per_1m": 0.0, "output_per_1m": 0.0, "cache_write_per_1m": 0.0, "cache_read_per_1m": 0.0, "reasoning_per_1m": 0.0, "zero_cost_local": true}}'::jsonb,
         now())
        """
    )

    # 2. Tenant budgets & egress policies (ADR-009, ADR-010)
    op.execute(
        """
        CREATE TABLE tenant_budgets (
            tenant_id uuid NOT NULL,
            billing_period text NOT NULL,
            timezone text NOT NULL DEFAULT 'UTC',
            cap_usd numeric(12,6) NOT NULL DEFAULT 100.000000 CHECK (cap_usd >= 0),
            cap_tokens bigint NOT NULL DEFAULT 5000000 CHECK (cap_tokens >= 0),
            settled_usd numeric(12,6) NOT NULL DEFAULT 0.000000 CHECK (settled_usd >= 0),
            reserved_usd numeric(12,6) NOT NULL DEFAULT 0.000000 CHECK (reserved_usd >= 0),
            settled_tokens bigint NOT NULL DEFAULT 0 CHECK (settled_tokens >= 0),
            reserved_tokens bigint NOT NULL DEFAULT 0 CHECK (reserved_tokens >= 0),
            overage_frozen boolean NOT NULL DEFAULT false,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, billing_period)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE tenant_egress_policies (
            tenant_id uuid PRIMARY KEY,
            data_egress_policy text NOT NULL DEFAULT 'private_network_only'
                CHECK (data_egress_policy IN ('private_network_only', 'allow_configured')),
            allowed_providers text[] NOT NULL DEFAULT ARRAY['local_deterministic', 'openai_compatible'],
            provider_configs_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )

    # 3. Audit runs, evaluations, findings, citations, attestations, approvals, reports, durable SSE
    op.execute(
        """
        CREATE TABLE audit_runs (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            project_id uuid NOT NULL,
            status text NOT NULL CHECK (status IN (
                'queued','running','awaiting_approval','resuming',
                'completed','failed','cancelled','migration_required'
            )),
            graph_version text NOT NULL DEFAULT 'audit_graph_v1',
            state_schema_version text NOT NULL DEFAULT '1.0',
            langgraph_pkg_version text NOT NULL DEFAULT '0.3',
            serializer_format_version text NOT NULL DEFAULT 'jsonplus-v1',
            rules_version text NOT NULL DEFAULT 'rules-v1',
            prompt_version text NOT NULL DEFAULT 'prompt-v1',
            model_config_version text NOT NULL DEFAULT 'local-v1',
            frozen_manifest_json jsonb NOT NULL,
            evaluation_revision integer NOT NULL DEFAULT 1,
            gate_revision integer NOT NULL DEFAULT 0,
            overall_score numeric(5,2),
            risk_tier text CHECK (risk_tier IS NULL OR risk_tier IN ('low','medium','high','critical')),
            budget_cap_usd numeric(12,6) NOT NULL DEFAULT 25.000000 CHECK (budget_cap_usd >= 0),
            budget_cap_tokens bigint NOT NULL DEFAULT 500000 CHECK (budget_cap_tokens >= 0),
            settled_usd numeric(12,6) NOT NULL DEFAULT 0.000000 CHECK (settled_usd >= 0),
            reserved_usd numeric(12,6) NOT NULL DEFAULT 0.000000 CHECK (reserved_usd >= 0),
            settled_tokens bigint NOT NULL DEFAULT 0 CHECK (settled_tokens >= 0),
            reserved_tokens bigint NOT NULL DEFAULT 0 CHECK (reserved_tokens >= 0),
            overage_frozen boolean NOT NULL DEFAULT false,
            idempotency_key text,
            cancel_requested boolean NOT NULL DEFAULT false,
            lease_owner text,
            lease_until timestamptz,
            fencing_generation bigint NOT NULL DEFAULT 0,
            initiated_by uuid NOT NULL,
            started_at timestamptz,
            completed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, project_id) REFERENCES audit_projects(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE llm_budget_reservations (
            tenant_id uuid NOT NULL,
            attempt_id uuid NOT NULL,
            run_id uuid,
            billing_period text NOT NULL,
            pricing_snapshot_id uuid NOT NULL REFERENCES model_pricing(id) ON DELETE RESTRICT,
            provider text NOT NULL,
            model_version text NOT NULL,
            capability_tier text NOT NULL,
            reserved_usd numeric(12,6) NOT NULL CHECK (reserved_usd >= 0),
            reserved_tokens bigint NOT NULL CHECK (reserved_tokens >= 0),
            settled_usd numeric(12,6) CHECK (settled_usd IS NULL OR settled_usd >= 0),
            settled_tokens bigint CHECK (settled_tokens IS NULL OR settled_tokens >= 0),
            status text NOT NULL CHECK (status IN (
                'reserved','settled','released_unsent','unknown','overage_settled'
            )),
            provider_request_id text,
            raw_usage_json jsonb,
            usage_status text NOT NULL DEFAULT 'pending'
                CHECK (usage_status IN ('pending','reported','estimated','unknown')),
            finish_reason text,
            created_at timestamptz NOT NULL DEFAULT now(),
            settled_at timestamptz,
            PRIMARY KEY (tenant_id, attempt_id),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE checklist_evaluations (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            run_id uuid NOT NULL,
            checklist_item_id uuid NOT NULL,
            evaluation_revision integer NOT NULL,
            status text NOT NULL CHECK (status IN ('pending','running','completed','failed','unknown')),
            retrieval_status text CHECK (retrieval_status IS NULL OR retrieval_status IN ('complete','degraded','failed')),
            citation_verification_status text CHECK (citation_verification_status IS NULL OR citation_verification_status IN ('verified','rejected','needs_visual_review')),
            evidence_coverage_status text CHECK (evidence_coverage_status IS NULL OR evidence_coverage_status IN ('coverage_incomplete','coverage_attested')),
            business_verdict text CHECK (business_verdict IS NULL OR business_verdict IN ('pass','fail','partial','needs_review')),
            severity text,
            rationale text,
            recommended_capa text,
            rule_trace_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            invocation_id uuid,
            attempt integer NOT NULL DEFAULT 0,
            lease_owner text,
            lease_until timestamptz,
            generation bigint NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, run_id, checklist_item_id, evaluation_revision),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, checklist_item_id) REFERENCES project_checklist_items(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE audit_findings (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            run_id uuid NOT NULL,
            checklist_item_id uuid NOT NULL,
            evaluation_id uuid NOT NULL,
            ai_verdict text NOT NULL CHECK (ai_verdict IN ('pass','fail','partial','needs_review')),
            final_verdict text NOT NULL CHECK (final_verdict IN ('pass','fail','partial','needs_review')),
            ai_severity text NOT NULL,
            final_severity text NOT NULL,
            title text NOT NULL,
            summary text NOT NULL,
            is_human_overridden boolean NOT NULL DEFAULT false,
            override_notes text,
            overridden_by uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, checklist_item_id) REFERENCES project_checklist_items(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, evaluation_id) REFERENCES checklist_evaluations(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE evidence_citations (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            finding_id uuid NOT NULL,
            document_version_id uuid NOT NULL,
            parse_id uuid NOT NULL,
            chunk_id uuid NOT NULL,
            document_sha256 bytea NOT NULL,
            citation_kind text NOT NULL CHECK (citation_kind IN (
                'verbatim_text','table_cell','ocr_region',
                'paraphrase_inference','missing_evidence_attestation'
            )),
            anchor_json jsonb NOT NULL,
            server_excerpt text NOT NULL,
            verification_status text NOT NULL CHECK (verification_status IN (
                'verified','rejected','needs_visual_review'
            )),
            verification_detail_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, finding_id) REFERENCES audit_findings(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, document_version_id) REFERENCES document_versions(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, parse_id) REFERENCES document_parses(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, chunk_id) REFERENCES document_chunks(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE missing_evidence_attestations (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            run_id uuid NOT NULL,
            checklist_item_id uuid NOT NULL,
            manifest_hash bytea NOT NULL,
            rule_version text NOT NULL,
            coverage_summary_json jsonb NOT NULL,
            attested_by uuid NOT NULL,
            attested_at timestamptz NOT NULL DEFAULT now(),
            notes text NOT NULL,
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, run_id, checklist_item_id),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, checklist_item_id) REFERENCES project_checklist_items(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE approval_requests (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            run_id uuid NOT NULL,
            gate_revision integer NOT NULL,
            status text NOT NULL CHECK (status IN ('preparing','pending','decided','invalidated')),
            content_digest_sha256 bytea NOT NULL,
            expected_checkpoint_id text,
            initiator_user_id uuid NOT NULL,
            substantive_editor_ids uuid[] NOT NULL DEFAULT ARRAY[]::uuid[],
            summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, run_id, gate_revision),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE approval_decisions (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            approval_request_id uuid NOT NULL,
            run_id uuid NOT NULL,
            gate_revision integer NOT NULL,
            decision text NOT NULL CHECK (decision IN ('approve','approve_with_edits','reject')),
            decided_by uuid NOT NULL,
            sod_policy_version text NOT NULL DEFAULT 'sod-v1',
            sod_exception_ref text,
            edits_json jsonb,
            comment text,
            idempotency_key text,
            consumed_at timestamptz,
            decided_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, run_id, gate_revision),
            FOREIGN KEY (tenant_id, approval_request_id) REFERENCES approval_requests(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE FUNCTION guard_approval_decision_immutability() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'approval_decisions are append-only';
            END IF;
            IF OLD.consumed_at IS NOT NULL
               OR NEW.consumed_at IS NULL
               OR NEW.approval_request_id <> OLD.approval_request_id
               OR NEW.run_id <> OLD.run_id
               OR NEW.gate_revision <> OLD.gate_revision
               OR NEW.decision <> OLD.decision
               OR NEW.decided_by <> OLD.decided_by
               OR NEW.sod_policy_version <> OLD.sod_policy_version
               OR NEW.sod_exception_ref IS DISTINCT FROM OLD.sod_exception_ref
               OR NEW.edits_json IS DISTINCT FROM OLD.edits_json
               OR NEW.comment IS DISTINCT FROM OLD.comment THEN
                RAISE EXCEPTION 'approval_decisions are immutable except one-time consumed_at mark';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_approval_decisions_immutable
        BEFORE UPDATE OR DELETE ON approval_decisions
        FOR EACH ROW EXECUTE FUNCTION guard_approval_decision_immutability()
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_approval_decisions_no_truncate
        BEFORE TRUNCATE ON approval_decisions
        FOR EACH STATEMENT EXECUTE FUNCTION guard_approval_decision_immutability()
        """
    )

    op.execute(
        """
        CREATE TABLE audit_reports (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            run_id uuid NOT NULL,
            report_revision integer NOT NULL,
            approval_decision_id uuid NOT NULL,
            format text NOT NULL CHECK (format IN ('json','pdf','xlsx')),
            storage_key text NOT NULL,
            content_sha256 bytea NOT NULL,
            created_by uuid,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, run_id, report_revision, format),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, approval_decision_id) REFERENCES approval_decisions(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE run_stream_events (
            tenant_id uuid NOT NULL,
            run_id uuid NOT NULL,
            seq bigint NOT NULL,
            event_type text NOT NULL,
            payload_json jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, run_id, seq),
            FOREIGN KEY (tenant_id, run_id) REFERENCES audit_runs(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    # Apply FORCE RLS and sp_app least-privilege grants on all public M3 tenant tables
    public_tenant_tables = (
        "tenant_budgets",
        "tenant_egress_policies",
        "audit_runs",
        "llm_budget_reservations",
        "checklist_evaluations",
        "audit_findings",
        "evidence_citations",
        "missing_evidence_attestations",
        "approval_requests",
        "approval_decisions",
        "audit_reports",
        "run_stream_events",
    )
    for table in public_tenant_tables:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL TO sp_app USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC, sp_app, sp_auth")
        if table == "approval_decisions":
            op.execute("GRANT SELECT, INSERT, UPDATE ON approval_decisions TO sp_app")
        else:
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO sp_app")

    # Helpful indexes
    for sql in (
        "CREATE UNIQUE INDEX audit_runs_idempotency ON audit_runs (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL",
        "CREATE INDEX audit_runs_project_created ON audit_runs (tenant_id, project_id, created_at DESC)",
        "CREATE INDEX llm_budget_res_run ON llm_budget_reservations (tenant_id, run_id, created_at DESC)",
        "CREATE INDEX checklist_eval_run ON checklist_evaluations (tenant_id, run_id, evaluation_revision)",
        "CREATE INDEX audit_findings_run ON audit_findings (tenant_id, run_id, created_at)",
        "CREATE INDEX evidence_citations_finding ON evidence_citations (tenant_id, finding_id)",
        "CREATE INDEX approval_requests_status ON approval_requests (tenant_id, status, created_at DESC)",
        "CREATE UNIQUE INDEX approval_decisions_idem ON approval_decisions (tenant_id, idempotency_key) WHERE idempotency_key IS NOT NULL",
        "CREATE INDEX run_stream_events_created ON run_stream_events (tenant_id, created_at)",
    ):
        op.execute(sql)

    # 4. Isolated langgraph schema (pre-created & owned by sp_migrator in 01_init.sql) with FORCE RLS (ADR-002, ADR-007)
    op.execute("REVOKE ALL ON SCHEMA langgraph FROM PUBLIC, sp_app, sp_auth")
    op.execute("GRANT USAGE ON SCHEMA langgraph TO sp_app")

    op.execute(
        """
        CREATE TABLE langgraph.checkpoints (
            tenant_id uuid NOT NULL,
            thread_id text NOT NULL,
            checkpoint_ns text NOT NULL DEFAULT '',
            checkpoint_id text NOT NULL,
            parent_checkpoint_id text,
            type text,
            checkpoint jsonb NOT NULL,
            metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, thread_id, checkpoint_ns, checkpoint_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE langgraph.checkpoint_blobs (
            tenant_id uuid NOT NULL,
            thread_id text NOT NULL,
            checkpoint_ns text NOT NULL DEFAULT '',
            channel text NOT NULL,
            version text NOT NULL,
            type text NOT NULL,
            blob bytea,
            PRIMARY KEY (tenant_id, thread_id, checkpoint_ns, channel, version)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE langgraph.checkpoint_writes (
            tenant_id uuid NOT NULL,
            thread_id text NOT NULL,
            checkpoint_ns text NOT NULL DEFAULT '',
            checkpoint_id text NOT NULL,
            task_id text NOT NULL,
            idx integer NOT NULL,
            channel text NOT NULL,
            type text,
            blob bytea NOT NULL,
            task_path text NOT NULL DEFAULT '',
            PRIMARY KEY (tenant_id, thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
        )
        """
    )

    for tbl in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        fq = f"langgraph.{tbl}"
        op.execute(f"ALTER TABLE {fq} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {fq} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {tbl}_tenant_isolation ON {fq} "
            f"FOR ALL TO sp_app USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )
        op.execute(f"REVOKE ALL ON {fq} FROM PUBLIC, sp_app, sp_auth")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {fq} TO sp_app")


def downgrade():
    for tbl in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
        op.execute(f"DROP TABLE IF EXISTS langgraph.{tbl}")
    op.execute("DROP TRIGGER IF EXISTS trg_approval_decisions_no_truncate ON approval_decisions")
    op.execute("DROP TRIGGER IF EXISTS trg_approval_decisions_immutable ON approval_decisions")
    op.execute("DROP FUNCTION IF EXISTS guard_approval_decision_immutability()")
    for table in (
        "run_stream_events",
        "audit_reports",
        "approval_decisions",
        "approval_requests",
        "missing_evidence_attestations",
        "evidence_citations",
        "audit_findings",
        "checklist_evaluations",
        "llm_budget_reservations",
        "audit_runs",
        "tenant_egress_policies",
        "tenant_budgets",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP TRIGGER IF EXISTS model_pricing_no_truncate ON model_pricing")
    op.execute("DROP TRIGGER IF EXISTS model_pricing_immutable ON model_pricing")
    op.execute("DROP TABLE IF EXISTS model_pricing")
    op.execute("DROP FUNCTION IF EXISTS reject_immutable_ledger_mutation()")
