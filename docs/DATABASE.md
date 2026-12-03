# Database Design Specification — SupplierPilot AI

- **Version**: v1.0 (Phase 1 Approved Baseline)
- **Engine**: PostgreSQL 16 + `pgvector >= 0.8.0` + `pg_trgm` (Official `pgvector/pgvector:pg16` image pinned by digest in production/private bundles)
- **ORM / Migration Stack**: SQLAlchemy 2.0 Async (`postgresql+psycopg` v3) + Alembic (strict versioned migrations; `create_all` forbidden in production)
- **Governed By**: [ADR-002](adr/ADR-002-multi-tenancy-isolation.md), [ADR-003](adr/ADR-003-postgresql-pgvector-database.md), [ADR-004](adr/ADR-004-file-storage-local-and-cloud.md), [ADR-006](adr/ADR-006-rag-hybrid-retrieval-citations.md), [ADR-007](adr/ADR-007-langgraph-agent-hitl-workflow.md), [ADR-008](adr/ADR-008-redis-celery-background-tasks.md), [ADR-009](adr/ADR-009-multi-model-llm-routing-cost-control.md), [ADR-010](adr/ADR-010-auth-rbac-security.md)

---

## 1. Roles, Schemas & Global Conventions

### 1.1 Three-Role Least-Privilege Model
| Role | Ownership / Privileges | Runtime Usage |
|---|---|---|
| `sp_migrator` | Owns all tables/schemas; runs Alembic DDL & index creation | One-shot `migrate` job **only**; never configured in API/Worker |
| `sp_auth` | Minimal `SELECT/INSERT/UPDATE` on `auth_*` control plane tables only; **zero access** to business tables | Pre-auth login, refresh rotation, OIDC callback, invitation acceptance, authoritative authz checks |
| `sp_app` | Non-owner, non-superuser, `NOBYPASSRLS`, no `TRUNCATE`, no DDL; `SELECT/INSERT/UPDATE/DELETE` on business tables (`INSERT/SELECT` ONLY on `audit_events`) | FastAPI business routes & Celery workers via `tenant_transaction()` |

### 1.2 Schemas
- `public` (or `app`): Core Auth Control Plane (`auth_*`), Business Domain tables, Outbox/Jobs, Governance/Ledger tables.
- `langgraph`: Isolated schema for `TenantAwarePostgresSaver` (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`), each carrying `tenant_id UUID NOT NULL` + `FORCE RLS`.

### 1.3 Column & Constraint Standards
- **Primary Keys**: Application-generated **UUIDv7** (`uuid` type) for chronological locality; all tenant business tables use composite primary key **`PRIMARY KEY (tenant_id, id)`** (or `UNIQUE (tenant_id, id)`).
- **Foreign Keys**: Every cross-table reference inside a tenant uses composite **`FOREIGN KEY (tenant_id, ref_id) REFERENCES parent(tenant_id, id)`**; evidence-chain tables enforce **`ON DELETE RESTRICT`**.
- **Timestamps**: Explicit `TIMESTAMPTZ NOT NULL DEFAULT now()`; never derive business time from UUIDv7.
- **Soft Delete Concurrency**: Main mutable entities (`suppliers`, `audit_projects`, `documents`) support `deleted_at TIMESTAMPTZ NULL`. Creating new references locks parent rows with `SELECT ... FOR SHARE` verifying `deleted_at IS NULL`; soft-delete uses `SELECT ... FOR UPDATE`.
- **RLS Policy Pattern (All Tenant Tables)**:
  ```sql
  ALTER TABLE <table> ENABLE ROW LEVEL SECURITY;
  ALTER TABLE <table> FORCE ROW LEVEL SECURITY;
  CREATE POLICY <table>_tenant_isolation ON <table>
    FOR ALL TO sp_app
    USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid);
  ```

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    auth_tenants_directory ||--o{ auth_memberships : has
    auth_users ||--o{ auth_memberships : belongs_to
    auth_tenants_directory ||--o{ suppliers : owns
    suppliers ||--o{ documents : provides
    documents ||--o{ document_versions : versions
    document_versions ||--o{ document_parses : parses
    document_parses ||--o{ document_chunks : splits_into
    document_chunks ||--o{ chunk_embeddings : embeds_in
    embedding_spaces ||--o{ chunk_embeddings : defines
    suppliers ||--o{ audit_projects : audited_by
    audit_projects ||--o{ project_document_versions : scopes
    document_versions ||--o{ project_document_versions : linked_to
    audit_projects ||--o{ audit_runs : executes
    audit_runs ||--o{ checklist_evaluations : evaluates
    audit_runs ||--o{ audit_findings : produces
    audit_findings ||--o{ evidence_citations : backed_by
    document_chunks ||--o{ evidence_citations : cited_from
    audit_runs ||--o{ approval_requests : gates
    approval_requests ||--o{ approval_decisions : decided_by
    audit_runs ||--o{ audit_reports : finalizes
```

---

## 3. Domain Schema Specification

### 3.1 Auth Control Plane (`sp_auth` accessible; no business document data)

| Table | Key Columns | Constraints & Indexes |
|---|---|---|
| `auth_tenants_directory` | `id UUID PK`, `slug TEXT UNIQUE`, `name TEXT`, `status TEXT` (`active`/`suspended`), `tenancy_type TEXT`, `settings_json JSONB`, `created_at`, `updated_at` | `UNIQUE (slug)` |
| `auth_users` | `id UUID PK`, `email_normalized TEXT UNIQUE`, `password_hash TEXT` (Argon2id, nullable for SSO-only), `display_name TEXT`, `status TEXT` (`active`/`disabled`), `created_at`, `updated_at` | `UNIQUE (email_normalized)` |
| `auth_memberships` | `tenant_id UUID`, `user_id UUID`, `role TEXT` (`tenant_admin`/`audit_manager`/`auditor`/`reviewer`/`viewer`), `status TEXT` (`active`/`revoked`), `authz_version BIGINT NOT NULL DEFAULT 1`, `updated_at` | `PK (tenant_id, user_id)`; hot lookup index for every request's authoritative check |
| `auth_refresh_tokens` | `id UUID PK`, `family_id UUID NOT NULL`, `tenant_id UUID NOT NULL`, `user_id UUID NOT NULL`, `token_sha256 BYTEA UNIQUE`, `csrf_token_sha256 BYTEA NOT NULL`, `expires_at TIMESTAMPTZ`, `consumed_at TIMESTAMPTZ`, `revoked_at TIMESTAMPTZ`, `created_at` | `INDEX (family_id)`, `INDEX (tenant_id, user_id)` |
| `auth_sso_connections` | `id UUID PK`, `tenant_id UUID NOT NULL`, `provider_type TEXT` (`oidc`), `issuer TEXT`, `client_id TEXT`, `client_secret_enc BYTEA` (AES-256-GCM + AAD), `enc_key_version INT`, `allowed_domains TEXT[]`, `enabled BOOLEAN` | `UNIQUE (tenant_id, issuer)` |
| `auth_external_identities` | `id UUID PK`, `tenant_id UUID NOT NULL`, `user_id UUID NOT NULL`, `issuer TEXT NOT NULL`, `subject TEXT NOT NULL`, `created_at` | `UNIQUE (tenant_id, issuer, subject)` |
| `auth_invitations` | `id UUID PK`, `tenant_id UUID NOT NULL`, `email_normalized TEXT NOT NULL`, `target_role TEXT NOT NULL`, `token_sha256 BYTEA UNIQUE`, `invited_by UUID NOT NULL`, `expires_at TIMESTAMPTZ`, `consumed_at TIMESTAMPTZ` | Single-use atomic consumption |
| `auth_api_keys` | `id UUID PK`, `tenant_id UUID NOT NULL`, `service_principal_id UUID NOT NULL`, `public_id TEXT UNIQUE NOT NULL`, `secret_sha256 BYTEA NOT NULL`, `scopes TEXT[] NOT NULL`, `resource_scope_json JSONB`, `expires_at TIMESTAMPTZ NOT NULL`, `revoked_at TIMESTAMPTZ`, `last_used_at TIMESTAMPTZ`, `created_by UUID NOT NULL` | `UNIQUE (public_id)`, `INDEX (tenant_id, revoked_at)` |

### 3.2 Suppliers & Audit Projects (`sp_app` + `FORCE RLS`)

| Table | Key Columns | Constraints & Indexes |
|---|---|---|
| `suppliers` | `tenant_id`, `id`, `code TEXT`, `legal_name TEXT NOT NULL`, `tax_or_credit_id TEXT`, `category TEXT`, `tier TEXT`, `org_unit TEXT` (grouping tag), `risk_level TEXT`, `metadata_json JSONB`, `created_at`, `updated_at`, `deleted_at` | `PK (tenant_id, id)`, partial `UNIQUE (tenant_id, code) WHERE deleted_at IS NULL` |
| `audit_templates` | `tenant_id`, `id`, `name TEXT NOT NULL`, `version INT NOT NULL`, `standard_code TEXT`, `scoring_rules_version TEXT`, `items_json JSONB NOT NULL`, `is_active BOOLEAN`, `created_by`, `created_at` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, name, version)` |
| `audit_projects` | `tenant_id`, `id`, `supplier_id UUID NOT NULL`, `template_id UUID`, `title TEXT NOT NULL`, `status TEXT` (`draft`/`active`/`in_review`/`completed`/`archived`), `org_unit TEXT`, `due_date DATE`, `owner_user_id UUID`, `created_at`, `updated_at`, `deleted_at` | `PK (tenant_id, id)`, `FK (tenant_id, supplier_id) -> suppliers` |
| `project_memberships` | `tenant_id`, `project_id`, `user_id`, `project_role TEXT` (`manager`/`auditor`/`reviewer`/`viewer`), `granted_at` | `PK (tenant_id, project_id, user_id)`, `FK (tenant_id, project_id) -> audit_projects` |
| `project_checklist_items` | `tenant_id`, `id`, `project_id`, `item_code TEXT NOT NULL`, `title TEXT NOT NULL`, `requirement_text TEXT NOT NULL`, `weight NUMERIC(6,2)`, `severity_default TEXT`, `allow_missing_evidence_fail BOOLEAN DEFAULT false`, `required_doc_types TEXT[]`, `rule_version TEXT NOT NULL`, `ordinal INT` | `PK (tenant_id, id)`, `FK (tenant_id, project_id) -> audit_projects`, `UNIQUE (tenant_id, project_id, item_code)` |

### 3.3 Documents, Parsing & Hybrid RAG (`sp_app` + `FORCE RLS`)

| Table | Key Columns | Constraints & Indexes |
|---|---|---|
| `documents` | `tenant_id`, `id`, `supplier_id`, `title TEXT NOT NULL`, `doc_type TEXT`, `legal_hold BOOLEAN DEFAULT false`, `created_by`, `created_at`, `updated_at`, `deleted_at` | `PK (tenant_id, id)`, `FK (tenant_id, supplier_id) -> suppliers` |
| `document_versions` | `tenant_id`, `id`, `document_id`, `version_number INT NOT NULL`, `object_id TEXT NOT NULL` (CSPRNG), `storage_key TEXT NOT NULL`, `original_filename TEXT NOT NULL`, `declared_mime TEXT`, `detected_mime TEXT`, `byte_size BIGINT NOT NULL`, `content_sha256 BYTEA NOT NULL`, `upload_status TEXT` (`uploading`/`ready`/`corrupted_missing`/`deleted`), `idempotency_key TEXT`, `uploaded_by`, `created_at` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, document_id, version_number)`, `UNIQUE (tenant_id, storage_key)`, `INDEX (tenant_id, content_sha256)` |
| `project_document_versions` | `tenant_id`, `project_id`, `document_version_id`, `status TEXT` (`active`/`revoked`), `added_by`, `added_at` | `PK (tenant_id, project_id, document_version_id)`, reverse `INDEX (tenant_id, document_version_id, project_id)` |
| `document_parses` | `tenant_id`, `id`, `document_version_id`, `parser_name TEXT`, `parser_version TEXT`, `ocr_model_version TEXT`, `parse_status TEXT` (`pending`/`running`/`complete`/`partial`/`failed`), `page_count INT`, `derived_ast_key TEXT`, `warnings_json JSONB`, `created_at`, `completed_at` | `PK (tenant_id, id)`, `FK (tenant_id, document_version_id) -> document_versions ON DELETE RESTRICT` |
| `document_chunks` | `tenant_id`, `id`, `document_version_id`, `parse_id`, `parent_chunk_id UUID`, `ordinal INT NOT NULL`, `node_type TEXT`, `content TEXT NOT NULL`, `provenance_json JSONB NOT NULL`, `search_tokens TEXT NOT NULL DEFAULT ''`, `tokenizer_version TEXT NOT NULL DEFAULT 'v1'`, `search_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, search_tokens)) STORED`, `ocr_confidence REAL`, `created_at` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, parse_id, ordinal)`, `FK (tenant_id, document_version_id) -> document_versions ON DELETE RESTRICT`, `GIN (search_tsv)`, `GIN (content gin_trgm_ops)`, `INDEX (tenant_id, document_version_id, parse_id, id)` |
| `document_identifiers` | `tenant_id`, `id`, `document_version_id`, `chunk_id`, `id_type TEXT` (`iso_standard`/`cert_no`/`tax_id`/`lot_no`/`date`), `raw_value TEXT NOT NULL`, `normalized_value TEXT NOT NULL`, `provenance_json JSONB` | `PK (tenant_id, id)`, `INDEX (tenant_id, normalized_value)`, `INDEX (tenant_id, document_version_id, id_type)` |
| `embedding_spaces` | `id UUID PK`, `provider_key TEXT NOT NULL`, `model_key TEXT NOT NULL`, `model_revision TEXT NOT NULL`, `dimensions INT NOT NULL CHECK (dimensions BETWEEN 1 AND 2000)`, `metric TEXT NOT NULL CHECK (metric = 'cosine')`, `preprocessing_revision TEXT NOT NULL`, `normalized BOOLEAN NOT NULL`, `query_prefix TEXT`, `doc_prefix TEXT`, `is_active BOOLEAN`, `created_at` | Immutable once referenced; global registry (`SELECT` granted to `sp_app`) |
| `chunk_embeddings` | `tenant_id`, `chunk_id`, `space_id UUID NOT NULL REFERENCES embedding_spaces(id) ON DELETE RESTRICT`, `embedding VECTOR NOT NULL`, `created_at` | `PK (tenant_id, chunk_id, space_id)`, `FK (tenant_id, chunk_id) -> document_chunks ON DELETE RESTRICT`; trigger enforces `vector_dims(embedding) = space.dimensions` and rejects zero vector; per-space partial expression HNSW index created via `CREATE INDEX CONCURRENTLY` |

### 3.4 Audit Execution, Findings, HITL Approvals & Reports (`sp_app` + `FORCE RLS`)

| Table | Key Columns | Constraints & Indexes |
|---|---|---|
| `audit_runs` | `tenant_id`, `id`, `project_id`, `status TEXT` (`queued`/`running`/`awaiting_approval`/`resuming`/`completed`/`failed`/`cancelled`/`migration_required`), `graph_version TEXT`, `state_schema_version TEXT`, `langgraph_pkg_version TEXT`, `serializer_format_version TEXT`, `rules_version TEXT`, `prompt_version TEXT`, `model_config_version TEXT`, `frozen_manifest_json JSONB NOT NULL`, `overall_score NUMERIC(5,2)`, `risk_tier TEXT`, `lease_owner TEXT`, `lease_until TIMESTAMPTZ`, `fencing_generation BIGINT DEFAULT 0`, `initiated_by UUID NOT NULL`, `started_at`, `completed_at` | `PK (tenant_id, id)`, `FK (tenant_id, project_id) -> audit_projects` |
| `checklist_evaluations` | `tenant_id`, `id`, `run_id`, `checklist_item_id`, `evaluation_revision INT NOT NULL`, `status TEXT` (`pending`/`running`/`completed`/`failed`/`unknown`), `retrieval_status TEXT`, `citation_verification_status TEXT`, `evidence_coverage_status TEXT`, `business_verdict TEXT`, `severity TEXT`, `rationale TEXT`, `recommended_capa TEXT`, `rule_trace_json JSONB`, `attempt INT DEFAULT 0`, `lease_owner TEXT`, `lease_until TIMESTAMPTZ`, `generation BIGINT DEFAULT 0`, `updated_at` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, run_id, checklist_item_id, evaluation_revision)` |
| `audit_findings` | `tenant_id`, `id`, `run_id`, `checklist_item_id`, `evaluation_id`, `ai_verdict TEXT`, `final_verdict TEXT`, `ai_severity TEXT`, `final_severity TEXT`, `title TEXT`, `summary TEXT`, `is_human_overridden BOOLEAN DEFAULT false`, `override_notes TEXT`, `overridden_by UUID`, `created_at`, `updated_at` | `PK (tenant_id, id)`, `FK (tenant_id, run_id) -> audit_runs` |
| `evidence_citations` | `tenant_id`, `id`, `finding_id`, `document_version_id`, `parse_id`, `chunk_id`, `document_sha256 BYTEA NOT NULL`, `citation_kind TEXT` (`verbatim_text`/`table_cell`/`ocr_region`/`paraphrase_inference`/`missing_evidence_attestation`), `anchor_json JSONB NOT NULL`, `server_excerpt TEXT`, `verification_status TEXT`, `verification_detail_json JSONB`, `created_at` | `PK (tenant_id, id)`, `FK (tenant_id, finding_id) -> audit_findings`, `FK (tenant_id, document_version_id) -> document_versions ON DELETE RESTRICT`, `FK (tenant_id, chunk_id) -> document_chunks ON DELETE RESTRICT` |
| `missing_evidence_attestations` | `tenant_id`, `id`, `run_id`, `checklist_item_id`, `manifest_hash BYTEA NOT NULL`, `rule_version TEXT NOT NULL`, `coverage_summary_json JSONB NOT NULL`, `attested_by UUID NOT NULL`, `attested_at TIMESTAMPTZ NOT NULL`, `notes TEXT` | `PK (tenant_id, id)` |
| `approval_requests` | `tenant_id`, `id`, `run_id`, `gate_revision INT NOT NULL`, `status TEXT` (`preparing`/`pending`/`decided`/`invalidated`), `content_digest_sha256 BYTEA NOT NULL`, `expected_checkpoint_id TEXT`, `initiator_user_id UUID NOT NULL`, `substantive_editor_ids UUID[] NOT NULL`, `summary_json JSONB`, `created_at`, `updated_at` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, run_id, gate_revision)` |
| `approval_decisions` | `tenant_id`, `id`, `approval_request_id`, `run_id`, `gate_revision INT NOT NULL`, `decision TEXT` (`approve`/`approve_with_edits`/`reject`), `decided_by UUID NOT NULL`, `sod_policy_version TEXT NOT NULL`, `sod_exception_ref TEXT`, `edits_json JSONB`, `comment TEXT`, `idempotency_key TEXT`, `consumed_at TIMESTAMPTZ`, `decided_at TIMESTAMPTZ NOT NULL DEFAULT now()` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, run_id, gate_revision)` (only 1 valid decision per gate revision); append-only trigger |
| `audit_reports` | `tenant_id`, `id`, `run_id`, `report_revision INT NOT NULL`, `approval_decision_id UUID NOT NULL`, `format TEXT` (`json`/`pdf`/`xlsx`), `storage_key TEXT NOT NULL`, `content_sha256 BYTEA NOT NULL`, `created_by UUID`, `created_at` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, run_id, report_revision, format)` |
| `capa_items` | `tenant_id`, `id`, `project_id`, `finding_id`, `title TEXT`, `action_plan TEXT`, `owner_email TEXT`, `due_date DATE`, `status TEXT` (`open`/`in_progress`/`verified_closed`), `closure_document_version_id UUID`, `created_at`, `updated_at` | `PK (tenant_id, id)` |

### 3.5 Background Jobs, Outbox, Fair Admission & LLM Budget Ledger (`sp_app` + `FORCE RLS` where tenant-scoped)

| Table | Key Columns | Constraints & Indexes |
|---|---|---|
| `background_jobs` | `tenant_id`, `id`, `job_type TEXT`, `resource_pool TEXT` (`parsing`/`indexing`/`audit`/`default`), `resource_id UUID`, `status TEXT` (`pending_admission`/`queued`/`running`/`completed`/`failed`/`cancelled`), `priority INT DEFAULT 0`, `progress_pct SMALLINT`, `stage TEXT`, `version BIGINT NOT NULL DEFAULT 1`, `cancel_requested BOOLEAN DEFAULT false`, `error_code TEXT`, `error_detail TEXT`, `created_at`, `updated_at` | `PK (tenant_id, id)`, `INDEX (resource_pool, status, priority DESC, created_at)` |
| `job_steps` | `tenant_id`, `id`, `job_id`, `step_key TEXT NOT NULL`, `status TEXT` (`queued`/`running`/`retryable`/`completed`/`failed`/`cancelled`), `attempt INT DEFAULT 0`, `max_attempts INT DEFAULT 3`, `next_attempt_at TIMESTAMPTZ`, `lease_owner TEXT`, `lease_until TIMESTAMPTZ`, `generation BIGINT DEFAULT 0`, `payload_json JSONB`, `result_json JSONB`, `updated_at` | `PK (tenant_id, id)`, `UNIQUE (tenant_id, job_id, step_key)`, `INDEX (status, lease_until)`, `INDEX (status, next_attempt_at)` |
| `outbox_events` | `id UUID PK`, `tenant_id UUID NOT NULL`, `event_type TEXT NOT NULL`, `target_queue TEXT NOT NULL`, `payload_json JSONB NOT NULL`, `status TEXT` (`pending`/`published`/`dead`), `attempts INT DEFAULT 0`, `available_at TIMESTAMPTZ DEFAULT now()`, `published_at TIMESTAMPTZ`, `created_at` | `INDEX (status, available_at)` for `FOR UPDATE SKIP LOCKED` publisher |
| `periodic_job_slots` | `job_name TEXT NOT NULL`, `scheduled_for_utc TIMESTAMPTZ NOT NULL`, `claimed_at TIMESTAMPTZ DEFAULT now()` | `PK (job_name, scheduled_for_utc)` prevents duplicate beat schedules |
| `tenant_admission_quotas` | `tenant_id UUID`, `resource_pool TEXT`, `max_concurrent INT NOT NULL`, `active_slots INT NOT NULL DEFAULT 0`, `weight INT NOT NULL DEFAULT 1`, `deficit_counter INT NOT NULL DEFAULT 0`, `updated_at` | `PK (tenant_id, resource_pool)` |
| `model_pricing` | `id UUID PK`, `provider TEXT NOT NULL`, `model_version TEXT NOT NULL`, `region TEXT`, `tier TEXT`, `currency TEXT DEFAULT 'USD'`, `pricing_json JSONB NOT NULL` (input/output/cache_write/cache_read/reasoning/vision rates), `effective_from TIMESTAMPTZ NOT NULL`, `effective_to TIMESTAMPTZ`, `created_at` | Append-only immutable price snapshots |
| `tenant_budgets` | `tenant_id UUID`, `billing_period TEXT` (`YYYY-MM`), `timezone TEXT DEFAULT 'UTC'`, `cap_usd NUMERIC(12,6)`, `cap_tokens BIGINT`, `settled_usd NUMERIC(12,6) DEFAULT 0`, `reserved_usd NUMERIC(12,6) DEFAULT 0`, `settled_tokens BIGINT DEFAULT 0`, `reserved_tokens BIGINT DEFAULT 0`, `overage_frozen BOOLEAN DEFAULT false`, `updated_at` | `PK (tenant_id, billing_period)` |
| `llm_budget_reservations` | `tenant_id`, `attempt_id UUID`, `run_id UUID`, `billing_period TEXT NOT NULL`, `pricing_snapshot_id UUID REFERENCES model_pricing(id)`, `reserved_usd NUMERIC(12,6) NOT NULL`, `reserved_tokens BIGINT NOT NULL`, `settled_usd NUMERIC(12,6)`, `settled_tokens BIGINT`, `status TEXT` (`reserved`/`settled`/`released_unsent`/`unknown`/`overage_settled`), `provider_request_id TEXT`, `raw_usage_json JSONB`, `finish_reason TEXT`, `created_at`, `settled_at` | `PK (tenant_id, attempt_id)` guarantees idempotent settlement |
| `audit_events` | `occurred_at TIMESTAMPTZ NOT NULL`, `id UUID NOT NULL`, `tenant_id UUID NOT NULL`, `actor_type TEXT`, `actor_id UUID`, `action TEXT NOT NULL`, `target_type TEXT NOT NULL`, `target_id UUID`, `request_id TEXT`, `payload_json JSONB NOT NULL` | `PARTITION BY RANGE (occurred_at)`; `PK (occurred_at, id)`; `INDEX (tenant_id, occurred_at DESC, id)`; `BEFORE UPDATE/DELETE/TRUNCATE` reject triggers on parent + every monthly child partition; `sp_app` granted `INSERT, SELECT` only |

---

## 4. Connection Pool & Partition Maintenance Budget

- **Local 16 GB Dev Baseline**: PostgreSQL `max_connections = 100`; `api` pool `5+5`, `worker` sync pool `4`, `langgraph` sync pool `4`, `auth` pool `4`.
- **Monthly Partition Automation**: A scheduled maintenance job ensures `audit_events` partitions exist for **current month + next 3 months** and raises an alert if < 2 future partitions exist.
- **CI Catalog Gate**: Automated CI test inspects `pg_tables`, `pg_class.relrowsecurity`, `pg_class.relforcerowsecurity`, `pg_policies`, and foreign key constraints to fail any PR that introduces a tenant table without `FORCE RLS` or composite tenant FKs.
