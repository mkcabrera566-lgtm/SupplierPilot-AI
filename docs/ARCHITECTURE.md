# System Architecture Specification — SupplierPilot AI

- **Version**: v1.0 (Phase 1 Approved Baseline)
- **Frozen Principle**: **Single Codebase, Unified Business Logic, Configurable Deployment Modes** (Local Development | Cloud SaaS | Enterprise Private / On-Premise).
- **ADR Traceability**: Governed by [ADR-001](adr/ADR-001-deployment-architecture.md) through [ADR-012](adr/ADR-012-docker-deployment-monitoring-backup-upgrade.md).

---

## 1. High-Level System Topology

SupplierPilot AI uses a **Modular Monolith + Isolated Async Worker + Ports & Adapters** architecture. All business rules live in domain modules (`backend/app/modules/*`) and never branch on `DEPLOY_MODE`; deployment-specific infrastructure (Storage, LLM Provider, OCR, Auth IdP, Redis/Postgres topology) is bound exclusively at the composition root via configuration and adapters.

```mermaid
flowchart TB
    subgraph Client["Browser Client (Vue 3 + TS + PDF.js + Fetch-SSE)"]
        UI[Audit & HITL Workbench]
    end

    subgraph Edge["Ingress / Reverse Proxy"]
        NGINX["Nginx (Same-Origin SPA + /api/* + SSE proxy_buffering off)"]
    end

    subgraph AppTier["Application Tier (Single Backend OCI Image Digest)"]
        API["FastAPI Stateless API (Async)"]
        SCHED["Fair Admission & Outbox Publisher"]
        BEAT["Celery Beat (Single Scheduler + DB Slot Dedup)"]
        W_OCR["Worker-OCR (Isolated Prefork + Offline RapidOCR)"]
        W_IDX["Worker-Indexing (Chunking + Embedding)"]
        W_AUD["Worker-Audit (Sync LangGraph + TenantAwarePostgresSaver)"]
        W_DEF["Worker-Default (Reports + Cleanup + Notifications)"]
    end

    subgraph DataTier["Persistence & Messaging"]
        PG[("PostgreSQL 16 + pgvector + pg_trgm\n(RLS + Composite FKs + Outbox + LangGraph Schema)")]
        REDIS_B[("Redis 7 Broker\n(AOF + noeviction)")]
        REDIS_C[("Redis 7 Cache / PubSub / RateLimit")]
        STORE[("StoragePort\n(LocalFS Named Vol / AWS S3 / MinIO)")]
    end

    subgraph ModelTier["ModelGatewayPort (Budgeted & Egress-Gated)"]
        LLM_SAAS["Cloud Providers\n(OpenAI / Anthropic / Gemini / Azure)"]
        LLM_PRIV["Private Network Inference\n(vLLM / Ollama / Corporate Gateway)"]
    end

    UI --> NGINX
    NGINX --> API
    API --> PG
    API --> REDIS_C
    API --> STORE
    SCHED --> PG
    SCHED --> REDIS_B
    BEAT --> PG
    REDIS_B --> W_OCR & W_IDX & W_AUD & W_DEF
    W_OCR & W_IDX & W_AUD & W_DEF --> PG
    W_OCR & W_IDX & W_AUD & W_DEF --> STORE
    W_IDX & W_AUD --> LLM_SAAS
    W_IDX & W_AUD --> LLM_PRIV
```

---

## 2. Four-Tier Deployment Matrix

| Dimension | Local Dev | Private Single-Node | Private HA | Cloud SaaS |
|---|---|---|---|---|
| **Runtime** | `docker-compose.yml` + `compose.dev.yml` | Offline Compose Bundle | Kubernetes + Helm | Multi-AZ Container Platform |
| **SLA / HA** | Dev only (16 GB host constraint) | **Explicitly Non-HA** (RPO ≤ 24h / RTO ≤ 2h baseline) | HA PG + HA Object Storage + Multi-replica | Multi-AZ Stateless + Managed HA PG/Redis/S3 |
| **Tenancy** | Multi-tenant (dev) or Single-tenant | Single-tenant root org (optional multi-org) | Single or multi-org | Strict Multi-tenant (RLS + Billing) |
| **Storage** | LocalFS (Named Volume) or `--profile s3` MinIO | LocalFS (Shared Named Volume) or Enterprise MinIO/S3 | Verified S3-Compatible | AWS S3 / Verified S3-Compatible |
| **Redis** | Single Redis (`noeviction`, bounded) | Single Redis (`noeviction`) or split | Split Broker + Cache | Split Managed Broker (`noeviction`+AOF) & Cache |
| **LLM Egress** | Configurable | Network Default-Deny + Allowlist (`private_network_only`) | NetworkPolicy Default-Deny | Tenant `data_egress_policy` governed |
| **Image Parity** | Dev hot-reload + Prod digest CI test | Exact Release OCI Digest (Offline Tarball) | Exact Release OCI Digest | Exact Release OCI Digest |

---

## 3. Security & Multi-Tenant Isolation Architecture (ADR-002 & ADR-010)

### 3.1 Three-Role Least-Privilege PostgreSQL Model
- **`sp_migrator`**: Table owner, used **only** during one-shot Alembic migration jobs. Never configured in runtime API/Worker pods.
- **`sp_auth`**: Auth Control Plane role. Limited to authentication tables (`auth_users`, `auth_tenants_directory`, `auth_memberships`, `auth_refresh_tokens`, `auth_sso_connections`, `auth_invitations`). **Zero access** to business tables (`documents`, `audit_findings`, etc.).
- **`sp_app`**: Runtime business role. Non-owner, non-superuser, `NOBYPASSRLS`, no `TRUNCATE`, no DDL. Bound by `ENABLE` + `FORCE ROW LEVEL SECURITY` on every tenant table.

### 3.2 Mandatory Transaction Entry Point
Every business database operation enters `tenant_transaction(session_factory, tenant_id)`:
1. Explicit transaction (`async with session.begin():` or sync equivalent); DBAPI `AUTOCOMMIT` is forbidden.
2. Asserts no stale session-level GUC contamination; executes parameterized `SELECT set_config('app.current_tenant_id', :tid, true)` before any savepoint or query.
3. RLS policy uses fail-closed predicate: `tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid`.
4. All tenant tables enforce composite keys `(tenant_id, id)` and composite foreign keys `(tenant_id, ref_id) ON DELETE RESTRICT` for audit evidence integrity.

### 3.3 Authentication, CSRF, Immediate Revocation & SoD
- **Tokens**: Short-lived Access JWT (15m, fixed algorithm allowlist, in-memory frontend only) + opaque Refresh Token (`__Host-sp_refresh`, `HttpOnly; Secure; SameSite=Lax; Path=/`, SHA-256 hashed in DB, atomic rotation with reuse-detection family revocation).
- **CSRF Defense**: All Cookie-authenticated state-changing endpoints (`POST` only) enforce exact `Origin` allowlist matching + session-bound `X-CSRF-Token` (constant-time comparison).
- **Immediate Revocation**: Protected endpoints read authoritative `(tenant_id, user_id)` status + `authz_version` + live roles from PostgreSQL (fail-closed if unavailable), overriding any stale JWT claims; high-risk writes (approval, export) re-verify inside the committing transaction.
- **Separation of Duties (SoD)**: Person-level tracking per `(approval_object, content_version)` prevents any initiator or substantive editor from approving/signing off their own version.
- **Secrets at Rest**: Tenant LLM API keys and OIDC client secrets encrypted with **AES-256-GCM** using versioned `ENCRYPTION_MASTER_KEY`, random 96-bit nonce, and AAD binding `(tenant_id, field_context)`.

---

## 4. Document Intelligence, Hybrid RAG & Evidence Verification (ADR-004, ADR-005, ADR-006)

### 4.1 Immutable Ingestion Pipeline
```mermaid
sequenceDiagram
    participant C as Client
    participant API as FastAPI
    participant ST as StoragePort
    participant PG as PostgreSQL
    participant SCH as Fair Admission Scheduler
    participant OCR as Worker-OCR (Sandboxed)

    C->>API: Stream Upload (actual byte count + SHA-256)
    API->>PG: Create document_version (UPLOADING)
    API->>ST: Put immutable key (CSPRNG object_id, fsync + os.replace)
    API->>PG: Same TX: READY + pending_admission job
    SCH->>PG: DRR lock tenant slot + write outbox_events
    SCH->>OCR: Dispatch bounded parsing step via Celery
    OCR->>ST: Read raw immutable object
    OCR->>OCR: OOXML guard + pypdfium2/pdfplumber/openpyxl + offline RapidOCR
    OCR->>PG: Persist parse_version + CanonicalProvenance + chunks + identifiers
```

### 4.2 License-Clean Parsing & Coordinate Contract
- **PDF**: `pypdfium2` + `pdfplumber` (zero AGPL `PyMuPDF` dependency).
- **OCR**: Offline pre-baked `RapidOCR` (ONNX Runtime CPU, pinned SHA-256 models) running in dedicated low-concurrency `worker-ocr` subprocess sandbox.
- **Excel**: Two-stage streaming parser (safe XML merge-cell extraction + `openpyxl read_only=True`), preserving formula expressions, cached values, and explicit `cache_status` (`present_unverified` | `missing` | `error`).
- **CanonicalProvenance v1**: 1-based PDF page, `pdf_points` (1/72 in), `bottom_left` origin relative to `crop_box`, explicit `rotation_deg`, `render_dpi`, and `image_to_pdf_matrix` — consumed directly by frontend `pdfjs-dist` `PageViewport` transforms.

### 4.3 Multi-Model Embedding Spaces & Three-Track Hybrid Retrieval
- `embedding_spaces` registry + `chunk_embeddings` with DB trigger validating `vector_dims(embedding) == space.dimensions` and rejecting zero vectors.
- Per-space partial expression HNSW index `USING hnsw ((embedding::vector(D)) vector_cosine_ops) WHERE space_id = '...'` enables SaaS (1536d) and Private (`bge-m3` 1024d / 768d) without cross-model graph contamination.
- **Three-Track Retrieval** (strictly scoped by caller project authorization + `project_document_versions` `EXISTS` + RLS):
  1. Exact Identifier B-tree (`document_identifiers`)
  2. Single Lexical Track (`search_tokens` → `search_tsv` GIN + `pg_trgm`, deduplicated)
  3. Dense Vector Track (exact cosine sort for small/selective projects ≤ 2,000 chunks; `hnsw.iterative_scan = 'strict_order'` with exact fallback for larger scopes)
- **Anti-Hallucination Contract**: Four orthogonal statuses (`retrieval_status`, `citation_verification_status`, `evidence_coverage_status`, `business_verdict`). Models select authorized source anchors; the server extracts verbatim quotes from immutable snapshots and verifies numbers/dates/units/negations deterministically.

---

## 5. Deterministic LangGraph Audit Engine & HITL Approval (ADR-007 & ADR-009)

### 5.1 Workflow Graph & Fault Tolerance
- **Nodes**: `load_context` → `evaluate_checklist_items` → `cross_document_consistency` → `deterministic_risk_score` → `hitl_approval_gate` (`interrupt()`) → `finalize_report`.
- **Execution Path**: Sync `TenantAwarePostgresSaver` (in `langgraph` schema with `tenant_id` + `FORCE RLS`) inside Celery `worker-audit` (initialized post-fork), eliminating async event-loop conflicts.
- **Per-Item Durability**: Every checklist item writes to `checklist_evaluations` guarded by lease + monotonic fencing `generation`. Worker OOM skips already-committed version-matching items.
- **Version Drainage**: `audit_runs` pins `graph_version`, `state_schema_version`, `rules_version`, `prompt_version`, `model_config_version`, and package/serializer versions. Upgrades drain suspended runs on compatible runners or block to `migration_required`.
- **Gapless HITL Protocol**: `approval_requests` starts as `preparing` → flips to `pending` only after interrupt checkpoint persistence is verified → approval API atomically transitions `pending → decided` + inserts immutable `approval_decisions` + writes `outbox_events` → resume worker verifies fencing token before finalizing versioned report.

### 5.2 ModelGateway & Atomic Budget Ledger (ADR-009)
- Native provider SDKs (`openai`, `anthropic`, `google-genai`) + `openai_compatible` (vLLM/Ollama) behind `ModelGatewayPort`.
- Logical capability tiers: `fast`, `balanced`, `reasoning`, `embedding`, `vision_ocr`.
- **Atomic Reservation Ledger**: Before each physical attempt (SDK implicit retries disabled), a PostgreSQL transaction locks `(tenant_monthly_budget, run_budget)` in fixed order and reserves worst-case cost/tokens; settles idempotently by `attempt_id`; timed-out requests stay `unknown` with worst-case reserve held for reconciliation.
- Append-only `model_pricing` snapshots; network default-deny + gateway endpoint validation for `private_network_only`.

---

## 6. Modular Monolith Code Organization (ADR-011)

```text
backend/app/
├── main.py                     # FastAPI composition root & lifespan
├── core/                       # Shared infrastructure ONLY (config, db/RLS, security, errors RFC 9457, logging, queue)
├── adapters/                   # Concrete infra implementations (storage/, llm/, parser/, ocr/, oidc/)
└── modules/                    # Vertical business domains (Import Linter enforced boundaries)
    ├── iam/                    # Auth control plane, tenants, memberships, roles, API keys, SSO
    ├── suppliers/              # Supplier master records, profiles, risk history
    ├── documents/              # Upload state machine, immutable versions, parsing orchestration, range proxy
    ├── rag/                    # Chunking, embedding spaces, 3-track hybrid search, citation verifier
    ├── audits/                 # Templates, projects, LangGraph workflows, deterministic scoring, reports, CAPA
    ├── approvals/              # HITL approval requests, decisions, SoD enforcement
    └── governance/             # Budget reservation ledger, LLM usage logs, append-only audit_events
```

### Frontend Architecture (`frontend/src/`)
- Vue 3 (`<script setup lang="ts">`) + Vite + TypeScript strict + Pinia + Vue Router + Vue I18n (`zh-CN`/`en-US`) + Element Plus (on-demand) + Tailwind CSS (Preflight disabled).
- Single static Docker image loads `/runtime-config.json` (`Cache-Control: no-store`, zero secrets) and talks to same-origin `/api/v1/*`.
- Typed contracts enforced in CI via deterministic OpenAPI 3.1 export → `openapi-typescript` → diff gate.
- Real-time updates via `@microsoft/fetch-event-source` (`Authorization: Bearer`, never JWT in URL) + subscribe-before-snapshot protocol + Nginx `proxy_buffering off` + 15–25s heartbeats.

---

## 7. Operations, Offline Delivery, Backup & Upgrade (ADR-012)

- **Compose Hygiene**: `docker-compose.yml` (production-compatible baseline) + explicit `compose.dev.yml` (never implicit `override` in prod); Named Volumes for all stateful data; LF line endings enforced via `.gitattributes` and CI.
- **Controlled Upgrades**: One-shot `migrate` container guarded by PostgreSQL advisory lock + Expand-Switch-Contract schema policy + `/health/ready` checking compatible revision range (not rigid `== head`).
- **Air-Gapped Closure**: Offline bundles include pinned digests for `pgvector/pgvector:pg16`, Redis, Nginx, App, and `worker-ocr` (pre-baked RapidOCR models + hashes, CJK fonts, `tiktoken` offline BPE cache, same-origin `pdfjs-dist` worker/CMaps/WASM, zero external CDN/Google Fonts).
- **Consistent Backups & Recovery**: V1 single-node uses quiesced-write consistent backup (`pg_dump -Fc` + verified object manifest); HA/SaaS uses physical base backup + continuous WAL PITR matched with immutable object retention. Encryption keys stored separately from backups; periodic isolated full-stack restore drills mandatory.
- **Observability**: Structured JSON logging (zero prompt/secret leakage); `/health/live` (zero external deps) & rate-limited cached `/health/ready`; `/metrics` bound to internal-only management port with zero high-cardinality labels (`tenant_id`/`user_id` forbidden).
