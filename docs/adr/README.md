# Architecture Decision Records (ADR) Index — SupplierPilot AI

All 12 mandatory architectural decisions (D01–D12) completed the formal **5-Round Gemini ↔ Codex Technical Research Protocol**:
- **Round 1**: Gemini Technical Proposal (`docs/research/DXX_r1_gemini.md`)
- **Round 2**: Codex Independent Technical Audit (`docs/research/DXX_r2_codex.md`)
- **Round 3**: Gemini Verification & Revision (`docs/research/DXX_r3_gemini.md`)
- **Round 4**: Codex Final Technical Re-Review (`docs/research/DXX_r4_codex.md`)
- **Round 5**: Gemini Final Architectural Decision & Approved ADR (`docs/adr/ADR-0XX-*.md`)

> **Governance Note**: `Status: Approved` authorizes the architectural design for engineering implementation (Phase 2+). Production release readiness for every ADR remains strictly gated on passing its documented runtime/security/load acceptance criteria.

## Decision Summary Matrix

| ID | Topic | Status | Rounds | Codex R4 Re-Review Outcome | Key Architectural Decision |
|---|---|---|---|---|---|
| [ADR-001](ADR-001-deployment-architecture.md) | D01 整体部署架构 | `Approved` | 5 | Design direction valid; cross-ADR P0s & host benchmarks gated | Modular Monolith + Isolated Workers + Ports & Adapters; single backend OCI digest; 4-tier SLA (Local / Private Single-Node Non-HA / Private HA / Cloud SaaS); network-level egress lock |
| [ADR-002](ADR-002-multi-tenancy-isolation.md) | D02 多租户与企业数据隔离 | `Approved` | 5 | 4 design details closed in R5; runtime negative tests gated | Shared Schema + 3-role PG (`sp_migrator`/`sp_auth`/`sp_app`) + `FORCE RLS` + composite tenant FKs + mandatory `tenant_transaction()` + `TenantAwarePostgresSaver` |
| [ADR-003](ADR-003-postgresql-pgvector-database.md) | D03 PostgreSQL、pgvector 与数据库设计 | `Approved` | 5 | 3 design clauses closed in R5; PG16 benchmarks gated | PG16 + `pgvector >= 0.8.0` + `pg_trgm` (pinned official digest); `embedding_spaces` + per-space partial HNSW; 3-track lexical/identifier index; monthly partitioned `audit_events` + tiered WORM model |
| [ADR-004](ADR-004-file-storage-local-and-cloud.md) | D04 本地及云端文件存储 | `Approved` | 5 | 4 design clauses closed in R5; contract tests gated | Pure `StoragePort` (`LocalFSBackend` + `S3CompatibleBackend` via `boto3` + bounded threadpool); CSPRNG immutable keys; `UPLOADING -> READY` + Outbox; API↔Worker challenge probe; raw/derived/reports separation |
| [ADR-005](ADR-005-document-parsing-pdf-word-excel.md) | D05 PDF、Word、Excel 文档解析 | `Approved` | 5 | `APPROVED_WITH_RESIDUAL_RISKS` | Zero AGPL (`pypdfium2` + `pdfplumber` replacing `PyMuPDF`); 2-stage streaming `openpyxl` preserving formulas & `cache_status`; offline pre-baked `RapidOCR`; sandboxed subprocess; `CanonicalProvenance` v1 |
| [ADR-006](ADR-006-rag-hybrid-retrieval-citations.md) | D06 RAG 混合检索与证据引用 | `Approved` | 5 | 3 P0 contract clauses closed in R5; eval benchmarks gated | 4 orthogonal statuses; server-generated verbatim citations from immutable anchors (no 0.85 fuzzy pass); `project_document_versions` authorization; exact fallback for small scopes + RRF |
| [ADR-007](ADR-007-langgraph-agent-hitl-workflow.md) | D07 LangGraph Agent 工作流和人工审批 | `Approved` | 5 | 2 P0 text clauses closed in R5; fault-injection gated | Deterministic LangGraph + sync `TenantAwarePostgresSaver`; version-routed drain; `checklist_evaluations` lease/fencing durability; `preparing -> pending -> decided` + Outbox + fencing resume |
| [ADR-008](ADR-008-redis-celery-background-tasks.md) | D08 Redis、Celery、后台任务 | `Approved` | 5 | `APPROVED_WITH_RESIDUAL_RISKS` | PG Transactional Outbox + bounded `job_steps` lease/fencing + pre-enqueue DRR fair tenant admission + subscribe-before-snapshot SSE + atomic cooperative cancellation |
| [ADR-009](ADR-009-multi-model-llm-routing-cost-control.md) | D09 多模型 API 接入及成本控制 | `Approved` | 5 | 2 strict-mode/invariant clauses closed in R5; load tests gated | Native-SDK `ModelGatewayPort` + capability tiers + PG atomic reservation ledger (strict upper-bound admission, `unknown` retention, overage freeze) + append-only `model_pricing` + network egress lock |
| [ADR-010](ADR-010-auth-rbac-security.md) | D10 身份认证、权限和安全 | `Approved` | 5 | `APPROVED_WITH_RESIDUAL_RISKS` | `__Host-sp_refresh` + exact Origin + session CSRF; per-request authoritative authz read (immediate revocation); person-level transactional SoD; scoped API keys; PKCE OIDC; AES-256-GCM + AAD |
| [ADR-011](ADR-011-vue3-fastapi-fullstack-architecture.md) | D11 Vue 3 与 FastAPI 前后端架构 | `Approved` | 5 | 3 P0 clauses aligned with ADR-005/008 in R5; proxy/CI tests gated | Vue 3 + TS + Element Plus + Tailwind (no Preflight) + same-origin `pdfjs-dist` (`CanonicalProvenance` v1 + `PageViewport`) + `@microsoft/fetch-event-source` + `/runtime-config.json`; FastAPI + RFC 9457 + CI OpenAPI/TS & Import Linter |
| [ADR-012](ADR-012-docker-deployment-monitoring-backup-upgrade.md) | D12 Docker 部署、监控、备份、升级 | `Approved` | 5 | `APPROVED_WITH_RESIDUAL_RISKS` | Non-root multi-stage images + explicit `docker-compose.yml` / `compose.dev.yml` + advisory-lock `migrate` + Expand-Switch-Contract + air-gapped dependency closure + quiesced consistent backup / DB PITR boundary + internal `/metrics` |

## Cross-Module Compatibility Verification

1. **Frozen Architecture Check**: Zero business logic branching on `DEPLOY_MODE`; Local, Cloud SaaS, and Enterprise Private share 100% identical domain rules, authorization paths, and release OCI image digests.
2. **Data & Isolation Consistency**: ADR-002 (`sp_app` + `FORCE RLS` + composite FKs) is consistently enforced across ADR-003 (schema/vectors), ADR-004 (storage prefixes + DB auth), ADR-006 (`project_document_versions`), ADR-007 (`TenantAwarePostgresSaver`), ADR-008 (trusted Outbox records), and ADR-010 (authoritative authz).
3. **Provenance & Rendering Alignment**: ADR-005 (`CanonicalProvenance` v1), ADR-006 (immutable anchor citations), and ADR-011 (PDF.js `PageViewport` overlay) share one single versioned coordinate contract.
4. **Async Reliability Alignment**: ADR-004 (upload publish), ADR-007 (HITL resume), and ADR-008 (fair admission & step execution) all share the single PostgreSQL Transactional Outbox + DB lease/fencing mechanism.
5. **Offline Private Parity**: ADR-001, ADR-005, ADR-009, ADR-011, and ADR-012 jointly close every hidden external network dependency (`pgvector` digest, RapidOCR models, CJK fonts, `tiktoken` cache, `pdfjs-dist` worker/CMaps/WASM, zero external CDN/fonts, network default-deny egress).
