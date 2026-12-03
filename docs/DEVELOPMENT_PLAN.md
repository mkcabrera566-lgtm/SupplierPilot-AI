# Formal Development & Implementation Plan — SupplierPilot AI

- **Version**: v1.0 (Phase 1 Formal Release)
- **Commander**: Gemini (Architecture Governance, ADR Maintenance, Task Assignment, Integration)
- **Technical Lead**: Codex (Independent Review, Implementation, Testing, Docker Deployment, Execution Reports)
- **Quality & Product Reviewer**: GPT (Milestone Quality Review & Acceptance)
- **Frozen Constraint**: Single codebase, unified business logic across **Local Dev**, **Cloud SaaS**, and **Enterprise Private** deployments.

---

## 1. Phase 1 Completion Summary (Current Gate)

All Phase 1 deliverables mandated by Master Execution Directive V1.0 are complete:
- Local development environment audited ([ENVIRONMENT_REPORT.md](ENVIRONMENT_REPORT.md)).
- Clean standalone Git repository `SupplierPilot-AI` initialized on `main` (zero reuse of prior projects).
- All 12 mandatory technical decisions (D01–D12) completed full 5-round Gemini ↔ Codex independent reviews and produced formal `Approved` ADRs ([docs/adr/README.md](adr/README.md)).
- Core specifications completed: [PRD.md](PRD.md), [ARCHITECTURE.md](ARCHITECTURE.md), [DATABASE.md](DATABASE.md), [API_SPEC.md](API_SPEC.md), and this [DEVELOPMENT_PLAN.md](DEVELOPMENT_PLAN.md).
- Production-compatible `docker-compose.yml`, explicit `compose.dev.yml`, `.env.example`, backend/frontend Dockerfiles, PostgreSQL init scripts, Nginx reverse proxy config, and verification scaffolds ready for Phase 2 execution.

---

## 2. Implementation Roadmap (Milestones M1–M4)

Every milestone delivers a **vertical, runnable, tested, and deployable slice** — never horizontal stubs. Each milestone ends with an implementation report from Codex, integration verification by Gemini, and formal quality review by GPT.

### Milestone M1 — Security Foundation, Multi-Tenancy, Storage & App Shell (Weeks 1–3)

**Goal**: Deliver a production-hardened multi-tenant backbone with proven zero cross-tenant leakage, secure auth/CSRF, streaming file upload/download, and a running Vue 3 + FastAPI + Docker stack.

| Work Package | Owner | Scope & ADR Alignment | Mandatory Verification Gate |
|---|---|---|---|
| **M1.1 Core DB, 3-Role RLS & Migrations** | Codex | Implement `sp_migrator`/`sp_auth`/`sp_app` init, Alembic base migrations, `tenant_transaction()` with GUC contamination guard, composite `(tenant_id, id)` FKs, monthly partitioned `audit_events` + triggers (ADR-002, ADR-003). | Real PG16 (direct + PgBouncer) negative cross-tenant CRUD/pool-reuse tests; CI catalog check 100% RLS coverage. |
| **M1.2 Auth Control Plane, CSRF & Immediate Revocation** | Codex | Implement Argon2id login, `__Host-sp_refresh` rotation + replay family revocation, exact `Origin` + session `X-CSRF-Token`, per-request authoritative `(tenant_id, user_id)` + `authz_version` check, AES-256-GCM secret encryption, RFC 9457 global errors (ADR-010, ADR-011). | Attack test suite: malicious sibling subdomain CSRF, `Origin: null`, refresh replay, immediate disable/downgrade, fail-closed on auth DB error. |
| **M1.3 StoragePort & Immutable Document Upload** | Codex | Implement pure `StoragePort` (`LocalFSBackend` with `fsync` + `os.replace` + bidirectional API↔Worker challenge probe; `S3CompatibleBackend` via `boto3` + bounded threadpool), `UPLOADING -> READY` + Outbox, actual-byte streaming limit, OOXML guard, single-Range `206`/`416`/`If-Range` proxy (ADR-004). | Crash-injection tests across upload/DB/Outbox boundaries; ZIP bomb rejection; LocalFS & MinIO contract test parity. |
| **M1.4 Supplier/Project CRUD & Vue 3 Shell** | Codex | Implement Supplier, Template, Audit Project & Project Membership CRUD; Vue 3 + TS + Element Plus + Tailwind (no Preflight) + Pinia + Vue I18n (`zh-CN`/`en-US`) + `/runtime-config.json` + CI OpenAPI 3.1 → `openapi-typescript` & Import Linter gates (ADR-011). | E2E login → create supplier → create project → upload/preview file; CI zero OpenAPI drift & Import Linter passing; Windows 16 GB host memory benchmark recorded. |

**M1 Exit Deliverable**: Live runnable Docker Compose stack + GPT M1 Quality Review Sign-off.

---

### Milestone M2 — Document Intelligence, Offline OCR & Hybrid RAG (Weeks 4–6)

**Goal**: Deliver license-clean multi-format parsing, offline RapidOCR, isolated embedding spaces, 3-track hybrid search, and accurate PDF evidence highlighting in the browser.

| Work Package | Owner | Scope & ADR Alignment | Mandatory Verification Gate |
|---|---|---|---|
| **M2.1 License-Clean Parsers & Subprocess Sandbox** | Codex | Implement `pypdfium2` + `pdfplumber` PDF parser (zero AGPL), two-stage streaming `openpyxl` (preserving merge anchors, formulas & `cache_status`), `python-docx`, `OOXMLSecurityGuard`, `CanonicalProvenance` v1, and resource-bounded subprocess runner (ADR-005). | SBOM check (zero `PyMuPDF`); Excel golden set (merged cells, missing formula cache never coerced to 0); ZIP bomb/XXE/OOM containment. |
| **M2.2 Offline RapidOCR & Fair Async Pipeline** | Codex | Package pinned SHA-256 RapidOCR models into `worker-ocr`, page-quality + region OCR routing, PG Transactional Outbox + `job_steps` lease/fencing + pre-enqueue DRR fair tenant admission + subscribe-before-snapshot SSE + cooperative cancel (ADR-005, ADR-008). | Air-gapped cold-start OCR test; Tenant A (500 docs) vs Tenant B (1 doc) fair scheduling SLA test; shortened `visibility_timeout` redelivery/fencing test. |
| **M2.3 Embedding Spaces & 3-Track Hybrid Search** | Codex | Implement `embedding_spaces` + `chunk_embeddings` dim/zero-vector trigger + per-space partial HNSW index, Chinese/English `search_tokens` + `pg_trgm` + `document_identifiers` B-tree, `project_document_versions` scoped search with small-scope exact cosine fallback + RRF + optional `RerankerPort` (ADR-003, ADR-006). | 1536d/1024d/768d isolation tests + `EXPLAIN (ANALYZE)` partial HNSW verification; recall@k vs exact top-k benchmark; project revocation negative tests across all 7 paths. |
| **M2.4 PDF.js Workbench & Coordinate Overlay** | Codex | Bundle same-origin `pdfjs-dist` worker/CMaps/standard fonts/WASM; render `CanonicalProvenance` v1 overlays via `PageViewport` transforms (handling rotation, CropBox, zoom, HiDPI DPR); graceful fallback banner on version mismatch (ADR-011). | Visual replay verification across 0/90/180/270°, non-zero CropBox, OCR skewed regions, and multi-page tables. |

**M2 Exit Deliverable**: End-to-end document upload → offline OCR → hybrid search → click-to-highlight PDF workbench + GPT M2 Quality Review Sign-off.

---

### Milestone M3 — LangGraph Audit Engine, HITL Approval & LLM Cost Control (Weeks 7–9)

**Goal**: Deliver the full deterministic enterprise audit workflow with anti-hallucination citation verification, atomic LLM budget ledger, and split-screen HITL approval with SoD.

| Work Package | Owner | Scope & ADR Alignment | Mandatory Verification Gate |
|---|---|---|---|
| **M3.1 ModelGateway & Atomic Budget Ledger** | Codex | Implement native SDK adapters (`openai`, `anthropic`, `google-genai`, `openai_compatible` for vLLM/Ollama), raw provider usage accounting, PG atomic 2-tier budget reservation/settlement (`unknown` retention, strict upper-bound admission, overage freeze), append-only `model_pricing`, network egress enforcement (ADR-009). | Concurrent multi-worker budget race test; crash/timeout `unknown` retention; provider usage reconciliation; private egress negative test. |
| **M3.2 Deterministic Citation Verifier & 4D Status** | Codex | Implement server-generated verbatim quote extraction from immutable anchors, exact number/date/unit/negation/identifier checks, OCR `needs_visual_review` crop attachment, `paraphrase_inference` labeling, and `missing_evidence_attestations` workflow (ADR-006). | Adversarial suite: `2026-11-30` vs `2026-11-03`, negation flips, wrong table cells, OCR `0/O`, hallucinated E-IDs, incomplete OCR zero-result (0% false missing-evidence `fail`). |
| **M3.3 LangGraph Workflow & TenantAwarePostgresSaver** | Codex | Implement version-pinned `audit_graph_v1`, sync `TenantAwarePostgresSaver` (`langgraph` schema + `FORCE RLS`), per-item `checklist_evaluations` lease/fencing durability, deterministic Python risk scoring engine, `preparing -> pending -> decided` HITL gate + fencing resume (ADR-007). | Fault-injection matrix: kill worker after 59/80 items (no re-run of committed items); kill at every approval/outbox/resume boundary; concurrent conflicting approvals; cross-version checkpoint drain/block; cross-tenant checkpoint negative tests. |
| **M3.4 Split-Screen HITL Workbench & SoD Enforcement** | Codex | Implement person-level transactional SoD, split-screen Approval Workbench (left: findings/verdicts/overrides/approval; right: live highlighted PDF/table viewer), durable `stream_events` SSE (`@microsoft/fetch-event-source` + `resync_required`) (ADR-010, ADR-011). | SoD bypass negative tests (initiator, editor, role-switch, API key); real Nginx SSE reconnect/token-expiry/revocation tests. |

**M3 Exit Deliverable**: Full supplier audit run from upload to human-approved locked decision + GPT M3 Quality Review Sign-off.

---

### Milestone M4 — Reporting, CAPA, Enterprise SSO/API Keys & Offline Delivery (Weeks 10–12)

**Goal**: Complete enterprise governance, audit report export, CAPA lifecycle, OIDC SSO, API keys, air-gapped private bundle, consistent backup/restore drills, and final production acceptance.

| Work Package | Owner | Scope & ADR Alignment | Mandatory Verification Gate |
|---|---|---|---|
| **M4.1 Reports (JSON/PDF/XLSX) & CAPA Module** | Codex | Implement idempotent versioned report generation (`audit_reports` + CJK fonts embedded), CAPA tracking with closure evidence, and `reports:read`/`reports:export` authorization (ADR-004, ADR-007, ADR-012). | Repeated resume idempotency test; CJK PDF export rendering check; report RBAC isolation test. |
| **M4.2 Enterprise OIDC SSO, API Keys & Governance Console** | Codex | Implement Authorization Code + PKCE `S256` OIDC + `(issuer, subject)` binding + SSRF-hardened discovery, scoped API Keys (`sp_live_*`), Governance UI (budget ledger, egress policy, append-only `audit_events` export, high-compliance WORM export option) (ADR-003, ADR-010). | OIDC attack tests (state/nonce/PKCE replay, wrong issuer, SSRF); API key scope intersection & revocation; Prompt Injection red-team suite. |
| **M4.3 Air-Gapped Private Bundle, Backup/Restore & Observability** | Codex | Finalize multi-stage non-root Dockerfiles, pinned digest offline bundle (PG+pgvector, Redis, Nginx, App, OCR models, CJK fonts, `tiktoken` cache, PDF.js assets), advisory-lock `upgrade.sh`, quiesced consistent `backup.sh` + `restore-verify.sh`, internal `/metrics` (ADR-001, ADR-012). | Clean offline VM install with zero DNS/outbound traffic (capture network traffic = 0 unexpected egress); full isolated DB+storage+key restore drill with measured RPO/RTO; concurrent migration & rollback drill; `/metrics` public-denial & cardinality check. |

**M4 Exit Deliverable**: Production-ready Cloud SaaS + Air-Gapped Enterprise Private release packages + GPT Final Acceptance Review.

---

## 3. Governance & Execution Protocol (Phase 2+)

1. **Task Assignment**: Gemini issues focused work-package briefs referencing exact ADR IDs and acceptance gates directly to Codex (no Project Owner approval needed for routine engineering tasks within approved ADRs).
2. **Mandatory Review Loop**: Codex implements + runs automated unit/integration/security tests and submits an execution report; Gemini verifies architectural compliance and cross-ADR compatibility; GPT performs milestone quality audit and acceptance.
3. **Escalation Boundary (Project Owner Required)**: Any production data deletion, irreversible contract migration, paid cloud service procurement, commercial license purchase (e.g., if a customer ever requests PyMuPDF commercial licensing), or public deployment requires explicit Project Owner approval.
4. **No Fabricated Evidence**: Every benchmark (16 GB Windows RAM, HNSW recall@k, OCR F1, RPO/RTO) must be backed by recorded execution output on real target infrastructure — zero synthetic or guessed numbers.
