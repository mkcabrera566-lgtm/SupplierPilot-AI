# API Specification — SupplierPilot AI

- **Version**: v1.0 (Phase 1 Approved Baseline)
- **Base Prefix**: `/api/v1` (Same-origin via Nginx in SaaS/Private; proxied by Vite in Local Dev)
- **Contract Standard**: OpenAPI 3.1 (auto-exported deterministically from FastAPI in CI → `openapi-typescript` → `frontend/src/api/schema.d.ts`)
- **Error Format**: **RFC 9457 Problem Details** (`Content-Type: application/problem+json`)
- **Governed By**: [ADR-002](adr/ADR-002-multi-tenancy-isolation.md), [ADR-004](adr/ADR-004-file-storage-local-and-cloud.md), [ADR-006](adr/ADR-006-rag-hybrid-retrieval-citations.md), [ADR-007](adr/ADR-007-langgraph-agent-hitl-workflow.md), [ADR-008](adr/ADR-008-redis-celery-background-tasks.md), [ADR-010](adr/ADR-010-auth-rbac-security.md), [ADR-011](adr/ADR-011-vue3-fastapi-fullstack-architecture.md)

---

## 1. Global Protocol Conventions

### 1.1 Authentication & Security Headers
| Mechanism | Usage | Rules |
|---|---|---|
| `Authorization: Bearer <access_jwt>` | Standard interactive API & SSE requests | 15m TTL, memory-only on frontend, verified against authoritative `(tenant_id, user_id)` DB state on every request (fail-closed) |
| `Authorization: ApiKey sp_live_<public_id>_<secret>` | ERP/SRM machine-to-machine integration | Scoped intersection (`key_scope ∩ service_principal ∩ tenant_policy ∩ resource_scope`), HTTPS only, forbidden on HITL approval endpoints |
| Cookie `__Host-sp_refresh` | Refresh & logout endpoints only | `HttpOnly; Secure; SameSite=Lax; Path=/` (prod); requires `POST` + exact `Origin` match + session-bound `X-CSRF-Token` |
| `X-Request-ID` | Request tracing | Server-generated UUID if absent; echoed in response header and RFC 9457 body |
| `Idempotency-Key` | State-mutating creates/decisions | Required on `POST` uploads, audit run starts, and approval decisions; replays return original response, conflicting payloads return `409 Conflict` |

### 1.2 Standard RFC 9457 Error Format
```json
{
  "type": "https://docs.supplierpilot.ai/errors/sod-violation",
  "title": "Separation of Duties Violation",
  "status": 403,
  "detail": "Initiators or substantive editors cannot approve their own audit version.",
  "instance": "/api/v1/approvals/0193a8f0-1234-7000-8000-000000000001/decision",
  "code": "APPROVAL_SOD_VIOLATION",
  "request_id": "req_0193a8f0a1b2c3d4",
  "errors": []
}
```
- Frontend maps `code` to localized (`zh-CN`/`en-US`) user messages and never parses raw exception text.
- Stack traces, SQL statements, internal secrets, and cross-tenant existence signals are strictly stripped.

### 1.3 Pagination & Filtering
- List endpoints support cursor or bounded page pagination: `?limit=20&cursor=<opaque>` (max `limit=100`), returning `{ "items": [...], "next_cursor": "...", "has_more": true }`.

---

## 2. Health, Runtime Config & Operational Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health/live` | Public | Zero-dependency process liveness probe (`200 OK`) |
| `GET` | `/health/ready` | Public (internal/LB) | Rate-limited cached readiness probe: PG connectivity + compatible Alembic schema range + Redis ping + Storage probe status |
| `GET` | `/runtime-config.json` | Public | Same-origin non-secret frontend config (`Cache-Control: no-store`): `brand_name`, `deploy_mode_hint`, `sso_enabled`, `supported_locales`, `max_upload_mb` |
| `GET` | `:<METRICS_PORT>/metrics` | Internal port only | Prometheus metrics (never exposed via public Nginx proxy; zero high-cardinality labels) |

---

## 3. Authentication & IAM (`/api/v1/auth`, `/api/v1/iam`)

| Method | Path | Auth / CSRF | Description |
|---|---|---|---|
| `GET` | `/api/v1/auth/csrf-bootstrap` | Exact `Origin` | Issues short-lived anonymous session + session-bound `csrf_token` prior to login |
| `POST` | `/api/v1/auth/login` | Exact `Origin` + `X-CSRF-Token` | Verifies email + password (Argon2id); returns Access JWT + active tenant (or authorized tenant list if multi-tenant) + sets rotated refresh cookie |
| `POST` | `/api/v1/auth/select-tenant` | Access/Pre-tenant + CSRF | Binds selected authorized `tenant_id` after verifying active membership |
| `POST` | `/api/v1/auth/refresh` | Refresh Cookie + `Origin` + `X-CSRF-Token` | Atomically rotates refresh token (reuse revokes session family); re-verifies active user, tenant & membership; returns fresh Access JWT |
| `POST` | `/api/v1/auth/logout` | Refresh Cookie + `Origin` + `X-CSRF-Token` | Revokes refresh token family and clears cookie |
| `GET` | `/api/v1/auth/me` | Bearer | Returns current authoritative user profile, tenant, live roles & permissions |
| `GET` | `/api/v1/auth/oidc/{tenant_slug}/authorize` | Public | Initiates OIDC Authorization Code + PKCE `S256` with server-bound `state`/`nonce` |
| `GET` | `/api/v1/auth/oidc/callback` | Bound browser session | Atomically consumes `state`, verifies ID token (`iss`/`aud`/`nonce`/JWKS), binds `(issuer, subject)`, sets session |
| `GET` | `/api/v1/iam/members` | `tenant_admin` | Lists tenant members & roles |
| `POST` | `/api/v1/iam/invitations` | `tenant_admin` | Creates single-use invitation token (hashed in DB) |
| `POST` | `/api/v1/iam/invitations/accept` | Authenticated + CSRF | Atomically consumes invitation after identity & role check |
| `PATCH` | `/api/v1/iam/members/{user_id}` | `tenant_admin` | Updates role or disables member (same TX bumps `authz_version` & revokes refresh tokens for immediate revocation) |
| `GET/POST/DELETE` | `/api/v1/iam/api-keys` | `tenant_admin` | Create (secret shown once, mandatory `expires_at`), list (public_id only), rotate/revoke service API keys |

---

## 4. Suppliers & Audit Projects (`/api/v1/suppliers`, `/api/v1/templates`, `/api/v1/projects`)

| Method | Path | Required Role | Description |
|---|---|---|---|
| `GET` / `POST` | `/api/v1/suppliers` | `viewer+` / `auditor+` | List/search or create supplier master record |
| `GET` / `PATCH` / `DELETE` | `/api/v1/suppliers/{supplier_id}` | `viewer+` / `auditor+` / `audit_manager+` | Get, update, or soft-delete supplier (`SELECT ... FOR UPDATE` lock) |
| `GET` / `POST` | `/api/v1/templates` | `viewer+` / `audit_manager+` | List or create versioned audit checklist templates |
| `GET` / `POST` | `/api/v1/projects` | `viewer+` / `audit_manager+` | List authorized audit projects or create project (clones immutable template checklist snapshot) |
| `GET` / `PATCH` | `/api/v1/projects/{project_id}` | Project member / `audit_manager+` | Get project overview, checklist items, linked documents & members |
| `POST` / `DELETE` | `/api/v1/projects/{project_id}/documents/{document_version_id}` | `auditor+` | Attach or revoke an immutable document version within project scope |
| `PUT` | `/api/v1/projects/{project_id}/members` | `audit_manager+` | Manage project-level member grants |

---

## 5. Documents, Parsing & Secure Evidence Streaming (`/api/v1/documents`)

| Method | Path | Required Role | Description |
|---|---|---|---|
| `POST` | `/api/v1/documents/upload` | `auditor+` + `Idempotency-Key` | Multipart streaming upload: counts actual bytes (413 on overflow), computes SHA-256, validates MIME + OOXML structure, writes immutable storage object, atomically transitions `UPLOADING -> READY` & enqueues `pending_admission` parse job |
| `GET` | `/api/v1/documents/{document_id}` | Authorized member | Get document metadata, version history, parse statuses & warnings (`complete`/`partial`/`failed`) |
| `GET` | `/api/v1/documents/{document_id}/versions/{version_id}/content` | Authorized member | Authenticated streaming proxy with single-Range support (`200`/`206`/`416`/`If-Range`; multi-Range returns full `200`), `X-Content-Type-Options: nosniff`, safe `Content-Disposition` |
| `GET` | `/api/v1/documents/{document_id}/versions/{version_id}/parsed-structure` | Authorized member | Returns parsed outline, tables & `CanonicalProvenance` v1 metadata for workbench viewer |
| `POST` | `/api/v1/documents/{document_id}/versions/{version_id}/reparse` | `auditor+` | Triggers new `parse_version` without overwriting historical audit citations |
| `DELETE` | `/api/v1/documents/{document_id}` | `audit_manager+` | Soft-delete (blocked if `legal_hold = true`; historical evidence citations remain intact via `ON DELETE RESTRICT`) |

---

## 6. Hybrid Search, Audit Runs & HITL Approvals (`/api/v1/projects/{id}/...`, `/api/v1/runs`, `/api/v1/approvals`)

| Method | Path | Required Role | Description |
|---|---|---|---|
| `POST` | `/api/v1/projects/{project_id}/search` | Project member | Scoped 3-track hybrid search (exact identifier + lexical + vector/exact fallback) returning chunks + `CanonicalProvenance` v1 + `retrieval_status` (`complete`/`degraded`) |
| `POST` | `/api/v1/projects/{project_id}/runs` | `auditor+` + `Idempotency-Key` | Starts deterministic LangGraph audit run over frozen manifest of checklist items & `READY`/`indexed` document versions |
| `GET` | `/api/v1/runs/{run_id}` | Project member | Returns run status, pinned versions, deterministic score/risk tier, per-item 4-dimensional statuses (`retrieval_status`, `citation_verification_status`, `evidence_coverage_status`, `business_verdict`) |
| `GET` | `/api/v1/runs/{run_id}/findings` | Project member | Lists findings with server-generated verbatim excerpts, `CanonicalProvenance` v1 anchors, OCR visual-review flags & human overrides |
| `POST` | `/api/v1/runs/{run_id}/missing-evidence-attestations` | `auditor+` | Submits formal auditor attestation over frozen manifest & complete ingestion coverage before a missing-evidence `fail` is valid |
| `POST` | `/api/v1/runs/{run_id}/cancel` | `auditor+` / `audit_manager+` | Requests cooperative cancellation (DB `cancel_requested = true`; atomic terminal state race resolution) |
| `GET` | `/api/v1/approvals` | `reviewer+` / `audit_manager+` | Lists `pending` HITL approval queue (`preparing` requests hidden until checkpoint verified) |
| `GET` | `/api/v1/approvals/{approval_id}` | `reviewer+` / `audit_manager+` | Full split-screen approval package (frozen content digest, findings, citations, risk score breakdown) |
| `POST` | `/api/v1/approvals/{approval_id}/decision` | `reviewer+` / `audit_manager+` + `Idempotency-Key` | Submits `approve` / `approve_with_edits` / `reject`. Inside 1 DB TX: re-verifies authz, person-level SoD, `gate_revision` & `content_digest_sha256`, transitions `pending -> decided`, appends `approval_decisions`, writes Outbox resume event |

---

## 7. Reports, CAPA & Governance (`/api/v1/reports`, `/api/v1/capa`, `/api/v1/governance`)

| Method | Path | Required Role | Description |
|---|---|---|---|
| `GET` | `/api/v1/runs/{run_id}/reports` | Project member (`reports:read`) | Lists immutable finalized report revisions (`json`/`pdf`/`xlsx`) |
| `GET` | `/api/v1/reports/{report_id}/download` | `reports:export` | Streams finalized report artifact with full audit logging |
| `GET` / `POST` / `PATCH` | `/api/v1/projects/{project_id}/capa` | Project member / `auditor+` | Create and track Corrective & Preventive Action items linked to findings |
| `GET` / `PUT` | `/api/v1/governance/budget` | `tenant_admin` | View monthly settled/reserved/unknown ledger & configure budget caps (lowering cap preserves commitments & sets `overage_frozen` if exceeded) |
| `GET` | `/api/v1/governance/llm-usage` | `tenant_admin` / `audit_manager` | Aggregated LLM token/cost analytics by run, provider & capability tier |
| `GET` / `PUT` | `/api/v1/governance/egress-policy` | `tenant_admin` | Manage tenant `data_egress_policy` & approved model providers (encrypted AES-256-GCM keys returned masked) |
| `GET` | `/api/v1/governance/audit-events` | `tenant_admin` | Query & export append-only `audit_events` (date-range filtered against monthly partitions) |

---

## 8. Real-Time SSE Streaming Specification (`/api/v1/stream/...`)

- **Client Transport**: `@microsoft/fetch-event-source` (`GET` with `Authorization: Bearer <token>`; zero JWT in URL).
- **Nginx Location**: `proxy_buffering off; proxy_cache off; proxy_read_timeout 300s;` + server keepalive comment `: keepalive\n\n` every 20s.

| Endpoint | Semantics | Event Types |
|---|---|---|
| `GET /api/v1/stream/jobs/{job_id}` | Snapshot-final-state guaranteed (subscribe Redis → read PG snapshot + `version` → dedup + periodic DB fallback) | `snapshot`, `progress`, `completed`, `failed`, `cancelled`, `error` |
| `GET /api/v1/stream/runs/{run_id}` | Durable ordered event stream (`Last-Event-ID` cursor validated against tenant & run, 7-day retention, At-Least-Once client dedup) | `run_snapshot`, `node_started`, `item_evaluated`, `approval_ready`, `run_completed`, `resync_required` |

### Versioned SSE Event Envelope (`v1`)
```text
id: 42
event: item_evaluated
data: {"schema_version":"1.0","seq":42,"run_id":"...","item_id":"...","business_verdict":"needs_review","citation_verification_status":"needs_visual_review","progress_pct":65,"timestamp":"2026-12-03T12:00:00Z"}
```
- If `Last-Event-ID` is expired or outside retention, server emits `event: resync_required` with `{"reason": "cursor_expired"}`, prompting the client to re-fetch `GET /api/v1/runs/{run_id}` and resubscribe from the returned `snapshot_seq`.
- Server terminates stream cleanly upon Access JWT expiry (or revocation/max connection age ≤ 15m), triggering single-flight refresh & reconnect on the client.
