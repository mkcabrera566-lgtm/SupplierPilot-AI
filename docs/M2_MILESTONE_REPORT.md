# Milestone M2 Completion & Verification Report — SupplierPilot AI

- **Milestone**: **M2 — Document Intelligence, Offline OCR, Hybrid RAG & PDF Evidence Workbench**
- **Status**: `Complete — Ready for GPT Quality Review & User Local Experience`
- **Date**: 2026-12-03
- **Governed By**: [ADR-002](adr/ADR-002-multi-tenancy-isolation.md), [ADR-003](adr/ADR-003-postgresql-pgvector-database.md), [ADR-005](adr/ADR-005-document-parsing-pdf-word-excel.md), [ADR-006](adr/ADR-006-rag-hybrid-retrieval-citations.md), [ADR-008](adr/ADR-008-redis-celery-background-tasks.md), [ADR-011](adr/ADR-011-vue3-fastapi-fullstack-architecture.md)

---

## 1. Delivered Work Packages

### M2.1 License-Clean Parsers & Subprocess Sandbox (ADR-005)
- **Zero AGPL Dependency Gate**: Verified via automated SBOM test (`tests/unit/test_m2_parsers.py::test_sbom_zero_agpl_pymupdf`) — zero `PyMuPDF` / `fitz` / `mupdf` in direct or transitive dependencies.
- **PDF Parser** (`backend/app/adapters/parser/pdf_parser.py`): Built on `pypdfium2` (Apache-2.0/BSD-3-Clause) + `pdfplumber` (MIT) with verified `CanonicalProvenance` v1 (`page` 1-based, `coord_unit="pdf_points"`, `coord_origin="bottom_left"`, `reference_box="crop_box"`, `rotation_deg ∈ {0,90,180,270}`), per-cell `pdfplumber` bounding boxes, explicit truncation/table-failure partial status tracking, and non-overwriting native vs. OCR separation.
- **Two-Stage Streaming Excel Parser** (`backend/app/adapters/parser/xlsx_parser.py`): Stage 1 OOXML relationship mapping + streaming XML `<mergeCell>` validation; Stage 2 dual-pass `openpyxl(read_only=True)` preserving `raw_anchor_value`, `merge_span`, `formula_expr`, `cached_value`, and explicit `cache_status` (`present_unverified` | `missing` | `error`, never coercing missing cache to `0` or `""`), plus isolated `xlrd` adapter for legacy `.xls` (`derived_from_conversion=True`).
- **DOCX Parser** (`backend/app/adapters/parser/docx_parser.py`): `python-docx` + full-stream Expat `OOXMLSecurityGuard` pre-validation; traverses body, headers/footers, and merged tables (`gridSpan`/`vMerge`), tracks `unparsed_elements`, and explicitly marks `page_number_guaranteed=False`.
- **Sandboxed Subprocess Supervisor** (`backend/app/adapters/parser/subprocess_runner.py`, `worker_entry.py`): Scrubbed allowlist env (zero DB/JWT secrets), ephemeral `cwd` & temp workspace, bounded wall-clock timeout with whole-process-group kill, fail-closed POSIX `RLIMIT_AS`/`RLIMIT_CPU`/`RLIMIT_FSIZE`/`RLIMIT_NPROC`, paired with network-isolated (`internal: true`), `read_only`, `cap_drop: [ALL]` `worker` container hardening in `docker-compose.yml`.

### M2.2 Offline RapidOCR, DRR Fair Admission, Outbox & SSE (ADR-005, ADR-008)
- **Offline RapidOCR** (`backend/app/adapters/parser/rapidocr_adapter.py`): Pre-bundled `rapidocr-onnxruntime` PP-OCRv4 CPU models with startup SHA-256 checksum verification (`OfflineOCRAssetError` on missing/tampered models, zero outbound network downloads) and bounded ONNX threads (`ORT_INTRA_OP_NUM_THREADS=2`, `ORT_INTER_OP_NUM_THREADS=1`).
- **Pre-Enqueue DRR Fair Admission** (`backend/app/core/queue/scheduler.py`): Deficit Round Robin with per-tenant `max_concurrent` quotas, PostgreSQL advisory-lock global concurrency coordination (`pg_try_advisory_lock`), rotating scheduler cursor, and atomic `pending_admission -> queued` + Outbox emission strictly inside `tenant_transaction()` (`sp_app` `FORCE RLS`).
- **DB-Clock Lease/Fencing & Recovery** (`backend/app/core/queue/leases.py`, `outbox.py`): `clock_timestamp()` atomic lease claims (`generation = generation + 1`), fenced result commits, unclaimed queued step recovery, dead-outbox slot cleanup, poison-pill isolation (`MAX_ATTEMPTS_EXCEEDED`), and atomic cooperative cancellation (including retryable steps).
- **Subscribe-Before-Snapshot SSE** (`backend/app/core/queue/sse.py`, `backend/app/modules/jobs/router.py`): Subscribes to Redis Pub/Sub before reading versioned PG snapshot, deduplicates stale versions, supports periodic DB fallback, and periodically re-authorizes active membership + project access (terminating on revocation).

### M2.3 Isolated Embedding Spaces & 3-Track Hybrid RAG (ADR-003, ADR-006)
- **Database Migration `0005_m2_parsing_rag_queue`** (`backend/alembic/versions/0005_m2_parsing_rag_queue.py`):
  - `document_parses`, `document_chunks` (stored `to_tsvector('simple', search_tokens)` + `gin_trgm_ops`), `document_identifiers`, `chunk_embeddings`, `tenant_admission_quotas` — all enforcing `FORCE RLS` + composite `(tenant_id, id)` foreign keys + `ON DELETE RESTRICT` on the evidence chain.
  - Global immutable `embedding_spaces` registry seeded with 384d (`sp-hash-v1`), 1024d (`bge-m3`), and 1536d (`text-embedding-3-small`), DB trigger enforcing exact `vector_dims` and rejecting zero vectors, plus per-space partial expression HNSW indexes (`idx_chunk_embeddings_hnsw_*`).
- **3-Track Hybrid Search** (`backend/app/modules/rag/`):
  - Mandatory caller → project authorization check before any document/chunk access.
  - Strict `project_document_versions(status='active')` scoping + full ingestion-coverage audit (`pending`/`partial`/`failed` parses transparently degrade `retrieval_status` rather than reporting false-complete empty results).
  - Track 1 Exact Identifier B-tree (`ISO`, cert IDs, tax IDs, dates, lot numbers) + Track 2 Unified Lexical (`search_tsv` + `pg_trgm` deduplicated) + Track 3 Isolated-Space Vector (exact cosine for scopes `<= 2000` chunks; `hnsw.iterative_scan = 'strict_order'` for large scopes; strict `space_id` + dimension validation) fused with RRF (`k=60`).

### M2.4 Same-Origin PDF.js Workbench & Enterprise UI Upgrade (ADR-011)
- **Enterprise Design System Upgrade** (`frontend/src/styles/main.css`, `App.vue`, `LoginView.vue`, `DashboardView.vue`, `DocumentsView.vue`): Deep obsidian sidebar, light hairline surfaces, semantic compliance pills, tabular numerals, split-screen enterprise login, and live SSE parse status tracking.
- **Same-Origin PDF.js Evidence Viewer** (`frontend/src/components/PdfEvidenceViewer.vue`, `frontend/scripts/copy-pdfjs-assets.mjs`): Worker, CMaps, and standard fonts served strictly from `/pdfjs/` (zero external CDN), authenticated binary fetch, `CanonicalProvenance` v1 → `PageViewport` coordinate & OCR polygon overlay with rotation/CropBox/zoom/HiDPI handling and graceful fallback banners.
- **Split-Screen Evidence Workbench** (`frontend/src/views/WorkbenchView.vue`): Project/document scope selector, 3-track hybrid search with track badges & RRF scores, parsed structure & Excel/DOCX table inspector, click-to-jump PDF coordinate highlighting, re-parse trigger, and `@microsoft/fetch-event-source` real-time SSE job progress.

---

## 2. Independent Codex Review Summary & Closure

Codex (`codex exec -s read-only`) performed an independent security and ADR compliance audit of M2.1–M2.3 ([docs/research/M2_backend_codex_review.md](research/M2_backend_codex_review.md)) and identified **1 P0, 8 P1, and 2 P2** findings. **All 11 findings were fixed and verified**:
1. **P0 Parser Sandbox Isolation**: Hardened `worker_entry.py` with fail-closed POSIX `RLIMIT_AS`/`RLIMIT_CPU`/`RLIMIT_FSIZE`/`RLIMIT_NPROC`, ephemeral `cwd`, output size cap, and network-isolated (`internal: true`) `read_only` `cap_drop: [ALL]` `worker` service in `docker-compose.yml`.
2. **P1 Unclaimed Queued Job Recovery**: Added unclaimed queued step timeout recovery to `reconcile_expired_leases` (covered by regression test).
3. **P1 Dead Outbox Slot Leak**: `publish_pending_outbox` atomically fails associated `queued` job/steps and decrements `active_slots` when an outbox event reaches `dead`.
4. **P1 Retryable Job Cancel Stuck**: `request_job_cancel` and `reconcile_expired_leases` now finalize `queued`/`retryable`/expired `running` steps immediately and release slots (covered by regression test).
5. **P1 Multi-Scheduler Over-Admission & Fairness**: Added PG advisory lock (`pg_try_advisory_lock`) per pool and rotating tenant cursor (`cursor_offset`) in `admit_fair_batch`.
6. **P1 Failed/Incomplete Parse Masking**: `pipeline.py` fails the job on `parse_status='failed'` while persisting the failed parse record; `search_service.py` audits coverage across all attached documents and propagates `retrieval_status='degraded'|'failed'` even when `authorized_chunk_count == 0`.
7. **P1 PDF Truncation & Table Failure Status**: Tracked `truncated`, `table_failures`, and `ocr_unavailable_pages` explicitly to set `parse_status='partial'`.
8. **P1 Cell/Row Evidence Provenance**: Mapped individual `pdfplumber` cell bboxes per cell, emitted row-window (`A1:D20`) Excel blocks, and explicitly marked text-sliced child chunks `precise_locatable=False`.
9. **P1 Mismatched Embedding Space**: Enforced strict `embedding_port.space_id == space_row['id']` check in `search_service.py` (covered by regression test).
10. **P2 Long-Lived SSE Authz Revocation**: Added periodic re-authorization callback (`reauthorize_fn`) inside `stream_job_events` verifying active membership + job authorization.
11. **P2 Embedding Batch Cardinality**: Validated `len(embeddings) == len(chunks)` and vector dimensions strictly with `zip(..., strict=True)` before DB commit.

---

## 3. Observed Verification Results (Real PG16 + Redis 7 + Windows 11 Host)

| Gate / Check | Command | Observed Result |
|---|---|---|
| Alembic Migration `0005` | `python -m app.core.db.migrate` | Exit `0` (PG16 + `pgvector 0.8.7` + `pg_trgm 1.6`) |
| Import Linter Architecture Gate | `lint-imports` | `Analyzed 72 files, 113 dependencies. Contracts: 3 kept, 0 broken.` |
| Ruff Static Analysis | `ruff check app tests` | `All checks passed!` (`0` errors) |
| Full Backend Test Suite | `pytest -v` | **`47 passed`** (live PG16 RLS catalog across 16 tenant tables, partial HNSW `EXPLAIN`, DRR fairness, lease fencing, SSE, RapidOCR on scanned PDF, rotated PDFs, Excel merges/missing formula cache, E2E upload→parse→search→revoke, Codex regressions) |
| OpenAPI 3.1 → TS Contract | `export_openapi.py` + `npm run api:types` | `28 paths` exported → `frontend/src/api/schema.d.ts` generated cleanly |
| Frontend Typecheck & Build | `npm run build` (`prepare:pdfjs` + `vue-tsc` + `vite build`) | Exit `0` (same-origin `/pdfjs/` bundled, `0` TS errors, built in `18.58s`) |
| Dev Compose & LF Line Endings | `infra/scripts/verify-dev.ps1` | Verified |
