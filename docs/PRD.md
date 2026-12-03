# Product Requirements Document (PRD) — SupplierPilot AI

- **Product Name**: SupplierPilot AI — Enterprise Audit Intelligence Platform
- **Version**: v1.0 (Phase 1 Baseline)
- **Status**: Approved Baseline (Pending GPT Product Review & Milestone Sign-off)
- **Deployment Architecture (Frozen)**: Single codebase, unified business logic, configurable across **Local Development**, **Cloud SaaS**, and **Enterprise Private / On-Premise Deployment**.

---

## 1. Executive Summary & Product Positioning

SupplierPilot AI is an **Enterprise Audit Intelligence Platform** built for corporate procurement, supplier quality engineering (SQE), legal/compliance, and internal audit teams.

> **Core Positioning Principle**: SupplierPilot AI is **NOT** a generic AI chat wrapper over uploaded PDFs. It is a deterministic, auditable, workflow-driven compliance verification platform where every AI-generated finding is grounded in verifiable document provenance, scored by deterministic business rules, and gated by mandatory human-in-the-loop (HITL) approval before final report issuance.

### Key Business Value
1. **70%+ Reduction in Manual Document Cross-Checking**: Automatically ingest supplier dossiers (ISO certificates, business licenses, RoHS/REACH test reports, SOP manuals, BOM/inspection Excel sheets, CAPA logs) and evaluate structured compliance checklists.
2. **Audit-Grade Traceability**: Every compliance judgment links directly to immutable document version IDs, page/sheet coordinates, bounding boxes/cell ranges, and verified source excerpts.
3. **Zero Silent AI Decisions**: High-risk non-conformities and final audit reports require formal human approval with Separation of Duties (SoD) and immutable audit trails.
4. **Enterprise Deployment Freedom**: Seamless parity between multi-tenant Cloud SaaS and isolated/air-gapped Enterprise Private deployments using the exact same software release.

---

## 2. Target Personas & Roles

| Role | Primary Responsibilities | Core Goals |
|---|---|---|
| **Audit Manager** (`audit_manager`) | Creates audit projects, selects audit templates, assigns auditors/reviewers, approves final reports, tracks supplier risk trends. | Standardized audit quality, timely completion, clear compliance risk visibility. |
| **Supplier Auditor / SQE** (`auditor`) | Onboards suppliers, uploads supplier evidence packages, launches AI audit runs, reviews draft findings, manages CAPA follow-ups. | Fast evidence extraction, accurate discrepancy detection, effortless evidence verification. |
| **Compliance Reviewer** (`reviewer`) | Inspects AI findings against highlighted source documents, approves/edits/rejects HITL approval requests. | Zero hallucinations, instant click-to-source verification, defensible sign-off records. |
| **Tenant Administrator** (`tenant_admin`) | Manages organization users/roles, SSO/OIDC configuration, model routing/data egress policies, monthly LLM budgets, audit log exports. | Strict data security, predictable AI cost, enterprise compliance governance. |
| **Read-Only Stakeholder** (`viewer`) | Procurement leads, executives, or external quality liaisons viewing finalized audit reports and supplier compliance scorecards. | Clear executive summaries and downloadable evidence-backed reports. |
| **Platform Admin** (`platform_admin`, SaaS only) | Provisions/suspends tenants, manages global pricing/quotas, monitors platform health. **Zero default access to tenant business data.** | Reliable multi-tenant operations with strict privacy boundaries. |

---

## 3. Core End-to-End Business Workflow

```mermaid
flowchart LR
    A[1. Supplier & Project Setup] --> B[2. Document Upload & Parsing]
    B --> C[3. Indexing & Evidence Readiness]
    C --> D[4. Checklist Audit Execution]
    D --> E[5. Cross-Document Consistency Check]
    E --> F[6. Deterministic Risk Scoring]
    F --> G[7. HITL Approval Workbench]
    G -->|Approve / Edit| H[8. Finalized Audit Report & CAPA]
    G -->|Reject / Request Evidence| B
```

### Stage 1: Supplier & Audit Project Management
- Maintain structured **Supplier Profiles** (legal name, unified credit code / tax ID, tier, category, region, risk rating, active certifications, org-unit tag).
- Manage reusable **Audit Checklist Templates** (e.g., ISO 9001 Quality Audit, IATF 16949 Automotive SQE, ESG/RoHS Compliance, Information Security Supplier Assessment) with weighted checklist items, severity rules (`critical` / `major` / `minor` / `observation`), and mandatory evidence types.
- Create **Audit Projects** binding a Supplier + Template (cloned snapshot of checklist items so template edits never corrupt in-flight audits) + Target Deadline + Assigned Auditor & Reviewer.

### Stage 2: Evidence Ingestion & Document Intelligence
- Upload multi-format supplier evidence packs: **PDF** (native digital + scanned/stamped), **Word (`.docx`)**, and **Excel (`.xlsx`)**.
- Enforce strict security validation (file size limit, magic-byte + structural OOXML validation, zip-bomb & XXE defense, immutable versioning with SHA-256).
- Asynchronous parsing pipeline with real-time SSE progress streaming:
  - Digital text & table extraction preserving exact provenance (`page`, `bbox`, `section_path`, `sheet`, `cell_range`).
  - Automatic per-page OCR fallback for scanned pages (works fully offline in private deployments).
  - Normalized identifier extraction (certificate numbers, license IDs, batch numbers, standard clauses).

### Stage 3: Hybrid Evidence Indexing
- Structure-aware chunking (respecting sections and repeating table headers on split sheets).
- Dual indexing in PostgreSQL: dense semantic embeddings (isolated per embedding model space) + Chinese/English lexical search + exact identifier B-tree index.
- Documents become `indexed` only when parsing, chunking, and embedding all succeed; partial failures expose clear diagnostics and one-click retry.

### Stage 4: Automated Audit Run (LangGraph Workflow)
- Auditor launches an **Audit Run** against a frozen snapshot of project checklist items and indexed document versions.
- For each checklist item:
  1. Hybrid RAG retrieval (dense + lexical + identifier match + RRF fusion + optional reranker) scoped strictly to the tenant and project documents.
  2. Structured LLM evaluation producing: `verdict` (`pass` | `fail` | `partial` | `missing_evidence` | `needs_human_review`), `severity`, `rationale`, `recommended_capa`, and structured `citations`.
  3. **Deterministic Citation Verification**: verifies chunk ownership and textual/numeric alignment against actual source chunks. Unverifiable claims are downgraded to `needs_human_review` — never silently emitted as verified findings.
- **Cross-Document Consistency Check**: verifies entity consistency across uploaded files (supplier legal name, certificate validity dates vs audit date, scope coverage, numeric discrepancies).
- **Deterministic Risk Scoring Engine**: computes overall audit score (0–100) and supplier risk tier (`low` / `medium` / `high` / `critical`) using transparent Python weighting rules (e.g., any open `critical` finding caps grade at `high`/`critical` regardless of average score).

### Stage 5: Human-in-the-Loop (HITL) Approval Workbench
- Workflow automatically pauses at the `hitl_approval_gate` checkpoint and creates a formal **Approval Request**.
- **Split-Screen Evidence Workbench**:
  - Left pane: Filterable checklist findings, AI rationale, confidence/evidence status, severity badges, and inline edit controls.
  - Right pane: Original PDF canvas renderer (`pdfjs-dist`) / structured DOCX & XLSX viewer with **click-to-jump yellow highlight overlays** mapped directly to citation provenance coordinates.
- Reviewer actions:
  - `Approve`: Accept findings as-is and trigger report finalization.
  - `Approve with Edits`: Override verdict/severity/notes on specific findings (preserving both original AI draft and human override in audit history) and finalize.
  - `Reject / Return`: Send back to auditor with comments requesting additional supplier documents or targeted re-evaluation.
- **Separation of Duties (SoD)**: By default, the auditor who initiated/edited a high-risk run cannot self-approve final sign-off (configurable per tenant for small teams).

### Stage 6: Finalized Audit Report & CAPA Tracking
- Once approved, the run transitions to immutable `completed` state and generates downloadable **Audit Reports** (structured JSON, formatted PDF, and Excel CAPA tracker).
- Non-conformities (`fail` / `partial`) can be promoted to **CAPA (Corrective and Preventive Action) Items** with owners, due dates, and closure verification evidence.

### Stage 7: Enterprise Governance, Cost & Observability
- **Tenant Governance Console**: Manage team roles, OIDC SSO connections, API keys, data egress policy (`allow_cloud_llm` | `approved_providers_only` | `private_network_only`), and monthly LLM cost/token budgets with soft alerts (80%) and hard circuit breakers (100%).
- **Audit Trail**: Append-only security & business event log recording authentication, document uploads/downloads, audit runs, HITL approval decisions, and configuration changes.

---

## 4. SaaS vs. Enterprise Private Feature Parity Matrix

| Capability | Local Dev | Cloud SaaS | Enterprise Private |
|---|---|---|---|
| Core Audit Workflow, RAG, HITL, Reports | Full | Full | Full (identical business code) |
| Tenancy Mode | Multi-tenant (dev default) or Single-tenant | Strict Multi-tenant (RLS + Billing) | Single-tenant root org (optional multi-subsidiary) |
| File Storage | LocalFS (Docker Named Volume) or MinIO profile | AWS S3 / Verified S3-Compatible | LocalFS / Shared Volume or Enterprise MinIO/S3 |
| Document Parsing & OCR | Local open-source parser + offline RapidOCR | Local parser + optional cloud/VLM OCR | 100% offline parser + pre-baked RapidOCR (optional private VLM) |
| LLM Providers | Configurable (OpenAI/Gemini/Anthropic/Ollama) | Managed multi-provider routing + pricing | Private OpenAI-compatible (vLLM/Ollama/Private Gateway) with egress lock |
| Authentication | Email/Password + JWT/Refresh | Email/Password + Enterprise OIDC SSO | Email/Password + Corporate OIDC SSO (Keycloak/ADFS/Azure AD) |
| Self-Service Tenant Signup | Optional dev seed | Enabled (or invite-only) | Disabled by default |

---

## 5. Non-Functional Requirements (NFRs)

1. **Data Isolation**: Zero cross-tenant leakage across PostgreSQL, pgvector, Redis, Object Storage, Celery jobs, and LangGraph checkpoints. Verified by automated negative cross-tenant tests in CI.
2. **Auditability & Evidence Integrity**: Immutable document versions, append-only `audit_events`, and deterministic citation verification on every finding.
3. **Performance Targets (Baseline)**:
   - Interactive CRUD API P95 < 300 ms.
   - Hybrid retrieval P95 < 500 ms per checklist query (with verified `recall@k` benchmarks).
   - 50-page digital PDF parsed & indexed < 60 s; 30-item audit run reaches HITL gate < 3 min (dependent on LLM provider latency).
4. **Resilience**: Zero task loss on worker crash (transactional outbox + idempotent per-item checkpointing); zero state loss across multi-day HITL approval pauses.
5. **Resource Efficiency**: Default local dev infrastructure fits safely within a 16 GB RAM developer workstation; single-node private deployment runs smoothly on an 8-core / 16–32 GB RAM enterprise VM.
6. **Internationalization**: Full UI and document processing support for **Simplified Chinese (`zh-CN`)** and **English (`en-US`)**.

---

## 6. Out of Scope for V1.0 (Explicitly Deferred)

- Real-time collaborative document editing (Google Docs-style CRDT).
- Open-ended autonomous agent tools with write access to external ERP/email systems (violates audit safety boundary).
- Custom fine-tuning or training of proprietary foundation models.
- Mobile native iOS/Android applications (responsive web workbench only).
- Complex multi-node active-active database clustering inside Docker Compose (Private HA uses Kubernetes/Helm + managed/dedicated HA database).

---

## 7. Release Milestones Overview

- **Phase 1 (Current)**: Environment audit, repository initialization, D01–D12 ADR decisions, PRD/Architecture/DB/API/DevPlan specs, Docker Compose foundation & local verification.
- **Phase 2 (M1 — Core Foundation)**: Auth/IAM + RLS multi-tenancy + Supplier/Project CRUD + LocalFS/S3 storage + Frontend shell.
- **Phase 3 (M2 — Document Intelligence & Hybrid RAG)**: PDF/DOCX/XLSX parsing + RapidOCR + `embedding_spaces` + Hybrid search + Evidence viewer.
- **Phase 4 (M3 — LangGraph Audit Engine & HITL)**: Deterministic audit workflow + Citation verifier + HITL split-screen approval workbench + Cost/budget guardrails.
- **Phase 5 (M4 — Reporting, Governance & Enterprise Readiness)**: PDF/Excel report export + CAPA tracking + Audit log export + Offline private deployment packaging & full security/load acceptance.
