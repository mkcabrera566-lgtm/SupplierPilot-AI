# Milestone M1 Completion & Verification Report — SupplierPilot AI

- **Milestone**: M1 — Security Foundation, Multi-Tenancy, Storage & App Shell
- **Completion Date**: 2026-12-03
- **Repository**: `d:\AIwork\SupplierPilot-AI` (branch `main`)
- **Governance Sign-Off**: Gemini (Project Commander) & Codex (Technical Implementation Lead — adversarial reviews on M1.2 & M1.3/M1.4, all P1 findings remediated and verified)
- **Ready For**: GPT Quality & Product Milestone Review + Proceeding to Milestone M2

---

## 1. Delivered Scope (M1.1 – M1.4)

### M1.1 — Core Database, 3-Role RLS & Advisory-Locked Migrations (ADR-002, ADR-003, ADR-012)
- Verified live Docker Desktop services (`pgvector/pgvector:pg16` with `vector 0.8.7` + `pg_trgm 1.6`, `redis:7-alpine` with `AOF + noeviction`).
- Implemented 3 least-privilege PostgreSQL roles (`sp_migrator`, `sp_auth`, `sp_app` — all `NOSUPERUSER`, `NOBYPASSRLS`) and `langgraph` schema.
- Implemented `tenant_transaction()` with fail-closed `SET LOCAL app.current_tenant_id` and active session-level GUC contamination detection (`TenantContextContaminationError`).
- Implemented advisory-locked Alembic migration runner (`python -m app.core.db.migrate`) and migrations `0001` through `0004`:
  - Auth Control Plane (`auth_*`, accessible ONLY by `sp_auth`).
  - 11 Tenant Business tables with composite `(tenant_id, id)` PKs/FKs and `ENABLE + FORCE ROW LEVEL SECURITY` (`sp_app` only, zero `TRUNCATE`, zero `sp_auth` access).
  - Monthly partitioned append-only `audit_events` (`2026_12` – `2027_04`) with `reject_audit_mutation()` triggers on parent and child partitions (`INSERT/SELECT` only for `sp_app`, `INSERT` only for `sp_auth`).

### M1.2 — Auth Control Plane, CSRF, Immediate Revocation & AES-256-GCM (ADR-010)
- Implemented Argon2id password hashing, versioned AES-256-GCM + 96-bit CSPRNG nonce + AAD (`tenant_id + field_context`) secret encryption, and fixed-algorithm HS256 Access JWT (15m TTL).
- Implemented exact `Origin` allowlist verification + session-bound `X-CSRF-Token` (including F5 page-reload CSRF re-binding on valid refresh cookie).
- Implemented atomic refresh rotation with replay-detection session family revocation, member-level `FOR UPDATE` serialization against revocation races, login rate limiting + failed login auditing, and per-request authoritative DB lookup (`(tenant_id, user_id)` + `authz_version` + live session family check, fail-closed `503` on store outage) so role downgrade, disable, and logout immediately invalidate unexpired Access JWTs.
- Implemented local-only dev seeder (`python -m app.cli seed-dev`).

### M1.3 — StoragePort, OOXML Security Guard, Range Proxy & Readiness (ADR-004, ADR-005, ADR-012)
- Implemented pure byte-stream `StoragePort` with `LocalFSBackend` (same-FS atomic `fsync` + `os.replace`, path traversal/symlink defense, bidirectional challenge probe) and `S3CompatibleBackend` (`boto3` + single-Range passthrough).
- Implemented ASGI pre-multipart `RequestBodyLimitMiddleware` (prevents unbounded disk spill before `UploadFile` parsing) and full-stream Expat `OOXMLSecurityGuard` (blocks ZIP bombs, unsafe paths, macros, and DTD/ENTITY declarations at ANY byte offset/encoding).
- Implemented `UPLOADING -> READY` state machine with tenant-scoped `idempotency_key` unique constraint, `upload_lease_until`, same-TX `background_jobs` + `job_steps` + `outbox_events` + `audit_events`, resource/project-authorized single-Range (`200`/`206`/`416`/`If-Range`, multi-Range `200`) download proxy, and single-flight rate-limited `/health/ready` verifying PG + compatible Alembic revision + Redis + Storage.

### M1.4 — Suppliers/Templates/Projects CRUD, Architecture CI Gates & Vue 3 Workbench (ADR-011)
- Implemented tenant-isolated CRUD for `/api/v1/suppliers`, `/api/v1/templates`, and `/api/v1/projects` (cloning immutable checklist snapshots, coordinating soft-deletes with `FOR SHARE`/`FOR UPDATE`, project-level membership enforcement, and `project_document_versions` attach/revoke).
- Enforced modular monolith boundaries via **Import Linter** (`3 kept, 0 broken` across 41 files / 51 dependencies) and deterministic **OpenAPI 3.1.0** export (`19 paths`).
- Built Vue 3 + TypeScript strict + Pinia + Vue Router + Vue I18n (`zh-CN`/`en-US`) + Element Plus + Tailwind CSS v4 (without Preflight) workbench shell consuming auto-generated `openapi-typescript` types (`src/api/schema.d.ts`), memory-only Access Token, single-flight 401 refresh, and `/runtime-config.json`.

---

## 2. Codex Review Dispositions (Zero Open Blockers)

1. **M1.2 Codex Review (5 P1s → All Fixed & Tested)**:
   - Serialized refresh rotation against member revocation via `FOR UPDATE OF m`.
   - Bound `sid` (`family_id`) into Access JWT and verified live session family in `get_current_principal()` so logout & replay immediately revoke active Access JWTs.
   - Added login rate limiting (`429`) and `auth.login_failed` auditing.
   - Unified CORS origins initialization in `create_app()` with loaded/overridden `Settings`.
   - Added F5 reload CSRF recovery in `/api/v1/auth/csrf-bootstrap` when an active refresh cookie exists.
2. **M1.3/M1.4 Codex Review (5 P1s → All Fixed & Tested)**:
   - Enforced project membership authorization on project reads/mutations and active `project_document_versions` + `project_memberships` check on document downloads (verified with same-tenant non-member `403` negative tests).
   - Added DB unique index `(tenant_id, idempotency_key)` + `upload_lease_until` (`0004_m1_upload_idempotency`).
   - Replaced 4096-byte XML sniff with full-stream Expat parser forbidding DTD/ENTITY at any offset (verified with >8 KB padded XXE test).
   - Added pre-multipart ASGI `RequestBodyLimitMiddleware`.
   - Added `asyncio.Lock` single-flight coalescing and 2.0s strict timeouts to `ReadinessChecker`.

---

## 3. Observed Verification Results (Real Live Execution)

| Gate | Command / Scope | Result |
|---|---|---|
| Migrations (`0001`–`0004`) | `python -m app.core.db.migrate` (live PG16 `sp_migrator`) | **PASS** (idempotent re-run clean) |
| Local Dev Seeder | `python -m app.cli seed-dev` (`DEPLOY_MODE=local`) | **PASS** (`demo-corp` + 3 roles seeded) |
| Backend Test Suite | `pytest -v` (live PG16 + Redis 7 + LocalFS) | **PASS** (**32/32 passed**) |
| Python Static Lint | `ruff check .` | **PASS** (0 errors) |
| Module Architecture Gate | `lint-imports` | **PASS** (**3 kept, 0 broken**) |
| OpenAPI 3.1 → TS Types | `export_openapi.py` + `npm run api:types` | **PASS** (19 paths → `schema.d.ts`) |
| Frontend Typecheck & Build | `npm run typecheck` + `npm run build` | **PASS** (`vue-tsc` + Vite build clean) |
| Compose & LF Enforcement | `infra/scripts/verify-dev.ps1` | **PASS** (Base + Dev + `app`/`s3` + 0 CRLF) |
| 16 GB Host Infra Memory | `docker stats --no-stream` | **PASS** (PG ~63 MiB + Redis ~12 MiB ≈ **75 MiB**) |

---

## 4. Next Milestone: M2 (Document Intelligence, Offline OCR & Hybrid RAG)

With M1 verified and committed cleanly, the project is ready to launch **Milestone M2**:
- **M2.1**: License-clean parsers (`pypdfium2` + `pdfplumber` + 2-stage streaming `openpyxl` + `python-docx`) + `CanonicalProvenance` v1 + subprocess sandbox.
- **M2.2**: Offline pre-baked `RapidOCR` + Transactional Outbox publisher + `job_steps` lease/fencing + pre-enqueue DRR fair tenant admission + SSE progress stream.
- **M2.3**: `embedding_spaces` + per-space partial HNSW index + Chinese/English 3-track hybrid search (`project_document_versions` scoped + exact cosine fallback).
- **M2.4**: Same-origin `pdfjs-dist` workbench with `PageViewport` coordinate overlay highlighting.
