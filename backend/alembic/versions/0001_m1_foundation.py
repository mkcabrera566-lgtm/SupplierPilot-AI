"""M1 control plane, tenant tables and append-only audit ledger."""

from alembic import op

revision = "0001_m1_foundation"
down_revision = None
branch_labels = None
depends_on = None

AUTH = {
    "auth_tenants_directory": "id uuid PRIMARY KEY, slug text NOT NULL UNIQUE, name text NOT NULL, status text NOT NULL, tenancy_type text NOT NULL, settings_json jsonb NOT NULL DEFAULT '{}'::jsonb, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()",
    "auth_users": "id uuid PRIMARY KEY, email_normalized text NOT NULL UNIQUE, password_hash text, display_name text NOT NULL, status text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()",
    "auth_memberships": "tenant_id uuid NOT NULL REFERENCES auth_tenants_directory(id), user_id uuid NOT NULL REFERENCES auth_users(id), role text NOT NULL, status text NOT NULL, authz_version bigint NOT NULL DEFAULT 1, updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (tenant_id,user_id)",
    "auth_refresh_tokens": "id uuid PRIMARY KEY, family_id uuid NOT NULL, tenant_id uuid NOT NULL, user_id uuid NOT NULL, token_sha256 bytea NOT NULL UNIQUE, csrf_token_sha256 bytea NOT NULL, expires_at timestamptz NOT NULL, consumed_at timestamptz, revoked_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), FOREIGN KEY (tenant_id,user_id) REFERENCES auth_memberships(tenant_id,user_id)",
    "auth_csrf_sessions": "id uuid PRIMARY KEY, tenant_id uuid NOT NULL, user_id uuid NOT NULL, token_sha256 bytea NOT NULL UNIQUE, expires_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), FOREIGN KEY (tenant_id,user_id) REFERENCES auth_memberships(tenant_id,user_id)",
    "auth_invitations": "id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES auth_tenants_directory(id), email_normalized text NOT NULL, target_role text NOT NULL, token_sha256 bytea NOT NULL UNIQUE, invited_by uuid NOT NULL, expires_at timestamptz NOT NULL, consumed_at timestamptz",
    "auth_api_keys": "id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES auth_tenants_directory(id), service_principal_id uuid NOT NULL, public_id text NOT NULL UNIQUE, secret_sha256 bytea NOT NULL, scopes text[] NOT NULL, resource_scope_json jsonb, expires_at timestamptz NOT NULL, revoked_at timestamptz, last_used_at timestamptz, created_by uuid NOT NULL",
}
TENANT = {
    "suppliers": "code text, legal_name text NOT NULL, tax_or_credit_id text, category text, tier text, org_unit text, risk_level text, metadata_json jsonb, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), deleted_at timestamptz",
    "audit_templates": "name text NOT NULL, version integer NOT NULL, standard_code text, scoring_rules_version text, items_json jsonb NOT NULL, is_active boolean NOT NULL DEFAULT true, created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (tenant_id,name,version)",
    "audit_projects": "supplier_id uuid NOT NULL, template_id uuid, title text NOT NULL, status text NOT NULL, org_unit text, due_date date, owner_user_id uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), deleted_at timestamptz, FOREIGN KEY (tenant_id,supplier_id) REFERENCES suppliers(tenant_id,id), FOREIGN KEY (tenant_id,template_id) REFERENCES audit_templates(tenant_id,id)",
    "project_memberships": "project_id uuid NOT NULL, user_id uuid NOT NULL, project_role text NOT NULL, granted_at timestamptz NOT NULL DEFAULT now(), UNIQUE (tenant_id,project_id,user_id), FOREIGN KEY (tenant_id,project_id) REFERENCES audit_projects(tenant_id,id)",
    "project_checklist_items": "project_id uuid NOT NULL, item_code text NOT NULL, title text NOT NULL, requirement_text text NOT NULL, weight numeric(6,2), severity_default text, allow_missing_evidence_fail boolean NOT NULL DEFAULT false, required_doc_types text[], rule_version text NOT NULL, ordinal integer, UNIQUE (tenant_id,project_id,item_code), FOREIGN KEY (tenant_id,project_id) REFERENCES audit_projects(tenant_id,id)",
    "documents": "supplier_id uuid, title text NOT NULL, doc_type text, legal_hold boolean NOT NULL DEFAULT false, created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), deleted_at timestamptz, FOREIGN KEY (tenant_id,supplier_id) REFERENCES suppliers(tenant_id,id)",
    "document_versions": "document_id uuid NOT NULL, version_number integer NOT NULL, object_id text NOT NULL, storage_key text NOT NULL, original_filename text NOT NULL, declared_mime text, detected_mime text, byte_size bigint NOT NULL, content_sha256 bytea NOT NULL, upload_status text NOT NULL, idempotency_key text, uploaded_by uuid, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (tenant_id,document_id,version_number), UNIQUE (tenant_id,storage_key), FOREIGN KEY (tenant_id,document_id) REFERENCES documents(tenant_id,id) ON DELETE RESTRICT",
    "project_document_versions": "project_id uuid NOT NULL, document_version_id uuid NOT NULL, status text NOT NULL, added_by uuid, added_at timestamptz NOT NULL DEFAULT now(), UNIQUE (tenant_id,project_id,document_version_id), FOREIGN KEY (tenant_id,project_id) REFERENCES audit_projects(tenant_id,id) ON DELETE RESTRICT, FOREIGN KEY (tenant_id,document_version_id) REFERENCES document_versions(tenant_id,id) ON DELETE RESTRICT",
    "background_jobs": "job_type text NOT NULL, resource_pool text NOT NULL, resource_id uuid, status text NOT NULL, priority integer NOT NULL DEFAULT 0, progress_pct smallint, stage text, version bigint NOT NULL DEFAULT 1, cancel_requested boolean NOT NULL DEFAULT false, error_code text, error_detail text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()",
    "job_steps": "job_id uuid NOT NULL, step_key text NOT NULL, status text NOT NULL, attempt integer NOT NULL DEFAULT 0, max_attempts integer NOT NULL DEFAULT 3, next_attempt_at timestamptz, lease_owner text, lease_until timestamptz, generation bigint NOT NULL DEFAULT 0, payload_json jsonb, result_json jsonb, updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE (tenant_id,job_id,step_key), FOREIGN KEY (tenant_id,job_id) REFERENCES background_jobs(tenant_id,id)",
    "outbox_events": "event_type text NOT NULL, target_queue text NOT NULL, payload_json jsonb NOT NULL, status text NOT NULL, attempts integer NOT NULL DEFAULT 0, available_at timestamptz NOT NULL DEFAULT now(), published_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()",
}
PREDICATE = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"


def upgrade():
    for name, columns in AUTH.items():
        op.execute(f"CREATE TABLE {name} ({columns})")
        op.execute(f"REVOKE ALL ON {name} FROM PUBLIC, sp_app, sp_auth")
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {name} TO sp_auth")
    for name, columns in TENANT.items():
        op.execute(
            f"CREATE TABLE {name} (tenant_id uuid NOT NULL, id uuid NOT NULL, {columns}, PRIMARY KEY (tenant_id,id))"
        )
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {name}_tenant_isolation ON {name} FOR ALL TO sp_app USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )
        op.execute(f"REVOKE ALL ON {name} FROM PUBLIC, sp_app, sp_auth")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO sp_app")
    for sql in [
        "CREATE UNIQUE INDEX suppliers_live_code ON suppliers (tenant_id,code) WHERE deleted_at IS NULL",
        "CREATE INDEX auth_refresh_family ON auth_refresh_tokens (family_id)",
        "CREATE INDEX auth_refresh_membership ON auth_refresh_tokens (tenant_id,user_id)",
        "CREATE INDEX auth_api_keys_revoked ON auth_api_keys (tenant_id,revoked_at)",
        "CREATE INDEX document_versions_hash ON document_versions (tenant_id,content_sha256)",
        "CREATE INDEX project_document_versions_reverse ON project_document_versions (tenant_id,document_version_id,project_id)",
        "CREATE INDEX background_jobs_admission ON background_jobs (resource_pool,status,priority DESC,created_at)",
        "CREATE INDEX job_steps_lease ON job_steps (status,lease_until)",
        "CREATE INDEX job_steps_next ON job_steps (status,next_attempt_at)",
        "CREATE INDEX outbox_pending ON outbox_events (status,available_at)",
    ]:
        op.execute(sql)
    op.execute("""CREATE TABLE audit_events (occurred_at timestamptz NOT NULL, id uuid NOT NULL,
        tenant_id uuid NOT NULL, actor_type text, actor_id uuid, action text NOT NULL,
        target_type text NOT NULL, target_id uuid, request_id text, payload_json jsonb NOT NULL,
        PRIMARY KEY (occurred_at,id)) PARTITION BY RANGE (occurred_at)""")
    op.execute(
        "CREATE INDEX audit_events_tenant_time ON audit_events (tenant_id,occurred_at DESC,id)"
    )
    op.execute("""CREATE FUNCTION reject_audit_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'audit events are append-only'; END $$""")
    op.execute(
        "CREATE TRIGGER audit_reject_mutation BEFORE UPDATE OR DELETE ON audit_events FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation()"
    )
    op.execute(
        "CREATE TRIGGER audit_reject_truncate BEFORE TRUNCATE ON audit_events FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_mutation()"
    )
    op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE audit_events FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY audit_events_tenant ON audit_events FOR ALL TO sp_app USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )
    op.execute(
        "CREATE POLICY audit_events_auth_insert ON audit_events FOR INSERT TO sp_auth WITH CHECK (true)"
    )
    op.execute("REVOKE ALL ON audit_events FROM PUBLIC, sp_app, sp_auth")
    op.execute("GRANT SELECT, INSERT ON audit_events TO sp_app")
    op.execute("GRANT INSERT ON audit_events TO sp_auth")
    op.execute("""CREATE FUNCTION ensure_audit_events_partition(month_start date) RETURNS void LANGUAGE plpgsql AS $$
    DECLARE start_date date; end_date date; partition_name text;
    BEGIN
      IF month_start IS NULL OR month_start <> date_trunc('month', month_start)::date THEN
        RAISE EXCEPTION 'month_start must be the first day of a month';
      END IF;
      start_date := month_start; end_date := (start_date + interval '1 month')::date;
      partition_name := 'audit_events_' || to_char(start_date, 'YYYY_MM');
      IF to_regclass(format('public.%I', partition_name)) IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM pg_inherits WHERE inhrelid = to_regclass(format('public.%I', partition_name)) AND inhparent = 'public.audit_events'::regclass) THEN
          RAISE EXCEPTION 'existing relation is not an audit partition';
        END IF;
        RETURN;
      END IF;
      EXECUTE format('CREATE TABLE public.%I PARTITION OF public.audit_events FOR VALUES FROM (%L) TO (%L)', partition_name, start_date, end_date);
      EXECUTE format('CREATE TRIGGER audit_reject_truncate BEFORE TRUNCATE ON public.%I FOR EACH STATEMENT EXECUTE FUNCTION public.reject_audit_mutation()', partition_name);
      EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', partition_name);
      EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', partition_name);
      EXECUTE format('CREATE POLICY audit_partition_tenant ON public.%I FOR ALL TO sp_app USING (tenant_id = NULLIF(current_setting(''app.current_tenant_id'', true), '''')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting(''app.current_tenant_id'', true), '''')::uuid)', partition_name);
      EXECUTE format('CREATE POLICY audit_partition_auth_insert ON public.%I FOR INSERT TO sp_auth WITH CHECK (true)', partition_name);
      EXECUTE format('REVOKE ALL ON public.%I FROM PUBLIC, sp_app, sp_auth', partition_name);
      EXECUTE format('GRANT SELECT, INSERT ON public.%I TO sp_app', partition_name);
      EXECUTE format('GRANT INSERT ON public.%I TO sp_auth', partition_name);
    END $$""")
    op.execute("REVOKE ALL ON FUNCTION ensure_audit_events_partition(date) FROM PUBLIC")
    for month in ("2026-12-01", "2027-01-01", "2027-02-01", "2027-03-01", "2027-04-01"):
        op.execute(f"SELECT ensure_audit_events_partition(DATE '{month}')")


def downgrade():
    op.execute("DROP FUNCTION ensure_audit_events_partition(date)")
    op.execute("DROP TABLE audit_events CASCADE")
    op.execute("DROP FUNCTION reject_audit_mutation()")
    for name in reversed(TENANT):
        op.execute(f"DROP TABLE {name}")
    for name in reversed(AUTH):
        op.execute(f"DROP TABLE {name}")
