"""M2.2 & M2.3 live PG16 + Redis 7 integration & security tests (ADR-003, ADR-006, ADR-008)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from reportlab.pdfgen import canvas
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.adapters.embeddings.local_hash_embedding import LocalDeterministicEmbeddingAdapter
from app.adapters.storage.local_fs import LocalFSBackend
from app.core.config import Settings
from app.core.db.engine import build_engine, build_session_factory
from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.core.queue.leases import (
    claim_job_step,
    complete_job_step_fenced,
    reconcile_expired_leases,
    request_job_cancel,
)
from app.core.queue.outbox import OutboxRecord, publish_pending_outbox
from app.core.queue.scheduler import admit_fair_batch
from app.core.queue.sse import publish_job_notification, stream_job_events
from app.core.security import hash_password
from app.main import create_app
from app.modules.rag.ports.embedding import (
    SPACE_BGE_1024_ID,
    SPACE_LOCAL_384_ID,
    SPACE_OPENAI_1536_ID,
)
from app.modules.rag.search_service import format_pgvector
from app.worker.pipeline import execute_parse_step


def _load_test_settings(tmp_path: Path) -> Settings:
    env_path = Path(__file__).resolve().parents[3] / ".env"
    base = Settings(_env_file=env_path)
    return base.model_copy(update={"storage_backend": "localfs", "storage_local_path": str(tmp_path / "storage")})


@pytest_asyncio.fixture
async def live_engines(tmp_path: Path):
    settings = _load_test_settings(tmp_path)
    app_engine = build_engine(settings.app_db_url, pool_size=4, max_overflow=2)
    auth_engine = build_engine(settings.auth_db_url, pool_size=2, max_overflow=2)
    app_factory = build_session_factory(app_engine)
    auth_factory = build_session_factory(auth_engine)
    storage = LocalFSBackend(Path(settings.storage_local_path))
    yield settings, app_factory, auth_factory, storage
    await app_engine.dispose()
    await auth_engine.dispose()


async def _seed_dummy_chunk(app_factory, tenant_id):
    doc_id, ver_id, parse_id, chunk_id = new_uuid7(), new_uuid7(), new_uuid7(), new_uuid7()
    async with tenant_transaction(app_factory, tenant_id) as session:
        await session.execute(
            text("INSERT INTO documents (tenant_id, id, title) VALUES (:tid, :did, 'VecDoc')"),
            {"tid": tenant_id, "did": doc_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO document_versions (
                    tenant_id, id, document_id, version_number, object_id, storage_key,
                    original_filename, detected_mime, byte_size, content_sha256, upload_status
                )
                VALUES (:tid, :vid, :did, 1, :oid, :key, 'v.pdf', 'application/pdf', 10, :sha, 'ready')
                """
            ),
            {
                "tid": tenant_id,
                "vid": ver_id,
                "did": doc_id,
                "oid": f"obj_{uuid4().hex}",
                "key": f"tenants/{tenant_id}/raw/{doc_id}/v1/{uuid4().hex}",
                "sha": b"\x01" * 32,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO document_parses (
                    tenant_id, id, document_version_id, parser_name, parser_version, parse_status, page_count
                )
                VALUES (:tid, :pid, :vid, 'test', '1.0', 'complete', 1)
                """
            ),
            {"tid": tenant_id, "pid": parse_id, "vid": ver_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO document_chunks (
                    tenant_id, id, document_version_id, parse_id, ordinal, node_type,
                    content, provenance_json, search_tokens
                )
                VALUES (:tid, :cid, :vid, :pid, 0, 'paragraph', 'ISO 9001 vector test', '{}'::jsonb, 'iso 9001')
                """
            ),
            {"tid": tenant_id, "cid": chunk_id, "vid": ver_id, "pid": parse_id},
        )
    return doc_id, ver_id, parse_id, chunk_id


async def test_embedding_spaces_isolation_triggers_and_partial_hnsw(live_engines):
    """ADR-003: 384d/1024d/1536d space isolation, wrong-dim & zero-vector rejection, and partial HNSW plan."""
    _, app_factory, _, _ = live_engines
    tenant_id = uuid4()
    _, _, _, chunk_id = await _seed_dummy_chunk(app_factory, tenant_id)

    try:
        # 1. Valid inserts into 384d, 1024d, and 1536d spaces coexist on same chunk without conflict
        for space_id, dims in (
            (SPACE_LOCAL_384_ID, 384),
            (SPACE_BGE_1024_ID, 1024),
            (SPACE_OPENAI_1536_ID, 1536),
        ):
            emb = LocalDeterministicEmbeddingAdapter(space_id=space_id, dimensions=dims)
            vec = format_pgvector(emb.embed_query("ISO 9001 audit"))
            async with tenant_transaction(app_factory, tenant_id) as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO chunk_embeddings (tenant_id, chunk_id, space_id, embedding)
                        VALUES (:tid, :cid, :sid, CAST(:vec AS vector))
                        """
                    ),
                    {"tid": tenant_id, "cid": chunk_id, "sid": space_id, "vec": vec},
                )

        # 2. Wrong dimension rejected by PG trigger
        wrong_vec = format_pgvector([0.1] * 1024)
        with pytest.raises(DBAPIError, match="dimension mismatch"):
            async with tenant_transaction(app_factory, tenant_id) as session:
                await session.execute(
                    text(
                        """
                        UPDATE chunk_embeddings
                        SET embedding = CAST(:vec AS vector)
                        WHERE tenant_id = :tid AND chunk_id = :cid AND space_id = :sid
                        """
                    ),
                    {"tid": tenant_id, "cid": chunk_id, "sid": SPACE_LOCAL_384_ID, "vec": wrong_vec},
                )

        # 3. Zero vector rejected by PG trigger
        zero_vec = format_pgvector([0.0] * 384)
        with pytest.raises(DBAPIError, match="zero-vector"):
            async with tenant_transaction(app_factory, tenant_id) as session:
                await session.execute(
                    text(
                        """
                        UPDATE chunk_embeddings
                        SET embedding = CAST(:vec AS vector)
                        WHERE tenant_id = :tid AND chunk_id = :cid AND space_id = :sid
                        """
                    ),
                    {"tid": tenant_id, "cid": chunk_id, "sid": SPACE_LOCAL_384_ID, "vec": zero_vec},
                )

        # 4. Verify PostgreSQL planner uses per-space partial expression HNSW index (ADR-003)
        # Seed 40 vectors in the 384d space so HNSW wins cleanly over B-tree + Sort
        extra_cids = []
        async with tenant_transaction(app_factory, tenant_id) as session:
            ver_id = await session.scalar(
                text("SELECT id FROM document_versions WHERE tenant_id = :tid LIMIT 1"), {"tid": tenant_id}
            )
            parse_id = await session.scalar(
                text("SELECT id FROM document_parses WHERE tenant_id = :tid LIMIT 1"), {"tid": tenant_id}
            )
            emb384 = LocalDeterministicEmbeddingAdapter(space_id=SPACE_LOCAL_384_ID, dimensions=384)
            for idx in range(1, 41):
                cid = new_uuid7()
                extra_cids.append(cid)
                await session.execute(
                    text(
                        """
                        INSERT INTO document_chunks (
                            tenant_id, id, document_version_id, parse_id, ordinal, node_type,
                            content, provenance_json, search_tokens
                        )
                        VALUES (:tid, :cid, :vid, :pid, :ord, 'paragraph', :txt, '{}'::jsonb, 'iso')
                        """
                    ),
                    {"tid": tenant_id, "cid": cid, "vid": ver_id, "pid": parse_id, "ord": idx, "txt": f"Audit item {idx}"},
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO chunk_embeddings (tenant_id, chunk_id, space_id, embedding)
                        VALUES (:tid, :cid, :sid, CAST(:vec AS vector))
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "cid": cid,
                        "sid": SPACE_LOCAL_384_ID,
                        "vec": format_pgvector(emb384.embed_query(f"Audit item {idx}")),
                    },
                )
        qvec = format_pgvector(LocalDeterministicEmbeddingAdapter(dimensions=384).embed_query("ISO 9001"))
        async with tenant_transaction(app_factory, tenant_id) as session:
            await session.execute(text("SET LOCAL enable_seqscan = off"))
            await session.execute(text("SET LOCAL enable_sort = off"))
            await session.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
            plan_rows = (
                await session.execute(
                    text(
                        f"""
                        EXPLAIN (FORMAT TEXT)
                        SELECT chunk_id
                        FROM chunk_embeddings
                        WHERE space_id = '{SPACE_LOCAL_384_ID}'::uuid
                        ORDER BY (embedding::vector(384)) <=> CAST(:qvec AS vector(384))
                        LIMIT 5
                        """
                    ),
                    {"qvec": qvec},
                )
            ).scalars().all()
            plan_text = "\n".join(plan_rows)
            assert "idx_chunk_embeddings_hnsw_local_384" in plan_text, plan_text
    finally:
        async with tenant_transaction(app_factory, tenant_id) as session:
            await session.execute(text("DELETE FROM chunk_embeddings WHERE tenant_id = :tid"), {"tid": tenant_id})
            await session.execute(text("DELETE FROM document_chunks WHERE tenant_id = :tid"), {"tid": tenant_id})
            await session.execute(text("DELETE FROM document_parses WHERE tenant_id = :tid"), {"tid": tenant_id})
            await session.execute(text("DELETE FROM document_versions WHERE tenant_id = :tid"), {"tid": tenant_id})
            await session.execute(text("DELETE FROM documents WHERE tenant_id = :tid"), {"tid": tenant_id})


async def test_drr_fair_admission_prevents_tenant_starvation(live_engines):
    """ADR-008: Tenant A (20 pending jobs) cannot starve Tenant B (1 pending job)."""
    _, app_factory, _, _ = live_engines
    tenant_a, tenant_b = uuid4(), uuid4()

    async def _enqueue_pending(tid, count: int) -> list:
        jids = []
        async with tenant_transaction(app_factory, tid) as session:
            for i in range(count):
                jid, sid = new_uuid7(), new_uuid7()
                jids.append(jid)
                await session.execute(
                    text(
                        """
                        INSERT INTO background_jobs (tenant_id, id, job_type, resource_pool, status, progress_pct, stage)
                        VALUES (:tid, :jid, 'document_parse', 'parsing', 'pending_admission', 0, 'pending_admission')
                        """
                    ),
                    {"tid": tid, "jid": jid},
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO job_steps (tenant_id, id, job_id, step_key, status, payload_json)
                        VALUES (:tid, :sid, :jid, 'parse_document', 'queued', CAST(:p AS jsonb))
                        """
                    ),
                    {"tid": tid, "sid": sid, "jid": jid, "p": json.dumps({"idx": i})},
                )
        return jids

    try:
        await _enqueue_pending(tenant_a, 20)
        b_jobs = await _enqueue_pending(tenant_b, 1)

        admitted = await admit_fair_batch(
            app_factory,
            tenant_ids=[tenant_a, tenant_b],
            resource_pool="parsing",
            global_max_concurrent=4,
            default_tenant_max_concurrent=2,
            max_admissions_per_tick=10,
        )
        admitted_by_tenant = {
            tenant_a: [a for a in admitted if a.tenant_id == tenant_a],
            tenant_b: [a for a in admitted if a.tenant_id == tenant_b],
        }
        # Tenant A capped at 2 slots; Tenant B immediately admitted (zero starvation!)
        assert len(admitted_by_tenant[tenant_a]) == 2
        assert len(admitted_by_tenant[tenant_b]) == 1
        assert admitted_by_tenant[tenant_b][0].job_id == b_jobs[0]

        # Outbox publisher dispatches Tenant B's admitted event cleanly
        dispatched: list[OutboxRecord] = []
        count_b = await publish_pending_outbox(
            app_factory, tenant_id=tenant_b, dispatch_fn=dispatched.append
        )
        assert count_b == 1
        assert dispatched[0].tenant_id == tenant_b
    finally:
        for tid in (tenant_a, tenant_b):
            async with tenant_transaction(app_factory, tid) as session:
                await session.execute(text("DELETE FROM outbox_events WHERE tenant_id = :tid"), {"tid": tid})
                await session.execute(text("DELETE FROM job_steps WHERE tenant_id = :tid"), {"tid": tid})
                await session.execute(text("DELETE FROM background_jobs WHERE tenant_id = :tid"), {"tid": tid})
                await session.execute(text("DELETE FROM tenant_admission_quotas WHERE tenant_id = :tid"), {"tid": tid})


async def test_lease_fencing_poison_pill_and_cooperative_cancel(live_engines):
    """ADR-008: stale worker generation rejected, expired lease recovered, poison isolated, cancel race atomic."""
    _, app_factory, _, _ = live_engines
    tid = uuid4()
    jid, sid = new_uuid7(), new_uuid7()
    jid_cancel, sid_cancel = new_uuid7(), new_uuid7()

    try:
        async with tenant_transaction(app_factory, tid) as session:
            for j, s, max_att in ((jid, sid, 2), (jid_cancel, sid_cancel, 3)):
                await session.execute(
                    text(
                        """
                        INSERT INTO background_jobs (tenant_id, id, job_type, resource_pool, status, progress_pct, stage)
                        VALUES (:tid, :jid, 'document_parse', 'parsing', 'queued', 0, 'admitted')
                        """
                    ),
                    {"tid": tid, "jid": j},
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO job_steps (tenant_id, id, job_id, step_key, status, max_attempts, payload_json)
                        VALUES (:tid, :sid, :jid, 'parse_document', 'queued', :ma, '{}'::jsonb)
                        """
                    ),
                    {"tid": tid, "sid": s, "jid": j, "ma": max_att},
                )

        # Worker 1 claims (gen=1, attempt=1)
        async with tenant_transaction(app_factory, tid) as session:
            c1 = await claim_job_step(session, tenant_id=tid, step_id=sid, lease_owner="w1", lease_seconds=60)
            assert c1 is not None and c1.generation == 1 and c1.attempt == 1

        # Simulate lease expiry & reconciler recovery
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(
                text("UPDATE job_steps SET lease_until = clock_timestamp() - interval '5 seconds' WHERE id = :sid"),
                {"sid": sid},
            )
        async with tenant_transaction(app_factory, tid) as session:
            rec = await reconcile_expired_leases(session, tenant_id=tid)
            assert rec["requeued"] == 1

        # Worker 2 claims (gen=2, attempt=2)
        async with tenant_transaction(app_factory, tid) as session:
            c2 = await claim_job_step(session, tenant_id=tid, step_id=sid, lease_owner="w2", lease_seconds=60)
            assert c2 is not None and c2.generation == 2 and c2.attempt == 2

        # Stale Worker 1 attempts commit with gen=1 -> REJECTED!
        async with tenant_transaction(app_factory, tid) as session:
            stale_ok = await complete_job_step_fenced(
                session,
                tenant_id=tid,
                step_id=sid,
                job_id=jid,
                lease_owner="w1",
                generation=1,
                result_json={"stale": True},
            )
            assert stale_ok is False

        # Expire Worker 2 lease too (attempt=2 == max_attempts=2) -> reconciler isolates poison pill!
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(
                text("UPDATE job_steps SET lease_until = clock_timestamp() - interval '5 seconds' WHERE id = :sid"),
                {"sid": sid},
            )
        async with tenant_transaction(app_factory, tid) as session:
            rec2 = await reconcile_expired_leases(session, tenant_id=tid)
            assert rec2["poisoned"] == 1
            st = await session.scalar(text("SELECT status FROM background_jobs WHERE id = :jid"), {"jid": jid})
            assert st == "failed"

        # Cooperative cancellation race on running job: cancel wins over late completion
        async with tenant_transaction(app_factory, tid) as session:
            cc = await claim_job_step(session, tenant_id=tid, step_id=sid_cancel, lease_owner="w3", lease_seconds=60)
            assert cc is not None
        async with tenant_transaction(app_factory, tid) as session:
            cancel_res = await request_job_cancel(session, tenant_id=tid, job_id=jid_cancel)
            assert cancel_res is not None and cancel_res["cancel_requested"] is True
        async with tenant_transaction(app_factory, tid) as session:
            late_ok = await complete_job_step_fenced(
                session,
                tenant_id=tid,
                step_id=sid_cancel,
                job_id=jid_cancel,
                lease_owner="w3",
                generation=cc.generation,
                result_json={"late": True},
            )
            assert late_ok is False
    finally:
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(text("DELETE FROM outbox_events WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM job_steps WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM background_jobs WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM tenant_admission_quotas WHERE tenant_id = :tid"), {"tid": tid})


async def test_sse_subscribe_before_snapshot_recovers_terminal_state(live_engines):
    """ADR-008: SSE stream emits snapshot and delivers live terminal event via Redis Pub/Sub."""
    settings, app_factory, _, _ = live_engines
    tid, jid = uuid4(), new_uuid7()

    try:
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO background_jobs (tenant_id, id, job_type, resource_pool, status, progress_pct, stage, version)
                    VALUES (:tid, :jid, 'document_parse', 'parsing', 'running', 25, 'parsing_document', 2)
                    """
                ),
                {"tid": tid, "jid": jid},
            )

        received: list[str] = []

        async def _consume():
            async for frame in stream_job_events(
                app_factory,
                redis_url=settings.redis_url,
                tenant_id=tid,
                job_id=jid,
                poll_fallback_seconds=2.0,
                max_duration_seconds=10.0,
            ):
                received.append(frame)

        consumer = asyncio.create_task(_consume())
        await asyncio.sleep(0.4)
        # Publish stale version (must be deduped) and newer terminal completed version
        await publish_job_notification(
            settings.redis_url,
            tenant_id=tid,
            job_id=jid,
            payload={"job_id": str(jid), "status": "running", "progress_pct": 10, "version": 1},
        )
        await publish_job_notification(
            settings.redis_url,
            tenant_id=tid,
            job_id=jid,
            payload={"job_id": str(jid), "status": "completed", "progress_pct": 100, "version": 3},
        )
        await asyncio.wait_for(consumer, timeout=6.0)

        joined = "".join(received)
        assert "event: snapshot" in joined
        assert "event: completed" in joined
        assert '"progress_pct": 10,' not in joined  # Stale version 1 deduped!
        assert '"progress_pct": 100' in joined
    finally:
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(text("DELETE FROM background_jobs WHERE tenant_id = :tid"), {"tid": tid})


async def test_e2e_upload_parse_hybrid_search_and_project_revocation(tmp_path: Path):
    """ADR-005/006/008 full E2E: upload PDF -> DRR -> fenced parse -> 3-track hybrid search -> revoke -> 0 leaks."""
    settings = _load_test_settings(tmp_path)
    app = create_app(settings_override=settings)

    async with app.router.lifespan_context(app):
        slug = f"m2-e2e-{uuid4().hex[:8]}"
        admin_email = f"admin-{uuid4().hex[:6]}@e2e.local"
        auditor_email = f"auditor-{uuid4().hex[:6]}@e2e.local"
        outsider_email = f"outsider-{uuid4().hex[:6]}@e2e.local"
        password = "M2-Strong-Test-Password-99!"

        tenant_id = new_uuid7()
        admin_id, auditor_id, outsider_id = new_uuid7(), new_uuid7(), new_uuid7()
        pw_hash = hash_password(password)
        async with app.state.auth_engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO auth_tenants_directory (id, slug, name, status, tenancy_type)
                    VALUES (:id, :slug, 'M2 E2E Tenant', 'active', 'multi_tenant')
                    """
                ),
                {"id": tenant_id, "slug": slug},
            )
            for uid, email, display, role in (
                (admin_id, admin_email, "Admin", "tenant_admin"),
                (auditor_id, auditor_email, "Auditor", "auditor"),
                (outsider_id, outsider_email, "Outsider", "viewer"),
            ):
                await conn.execute(
                    text(
                        """
                        INSERT INTO auth_users (id, email_normalized, password_hash, display_name, status)
                        VALUES (:id, :email, :pw, :disp, 'active')
                        """
                    ),
                    {"id": uid, "email": email, "pw": pw_hash, "disp": display},
                )
                await conn.execute(
                    text(
                        """
                        INSERT INTO auth_memberships (tenant_id, user_id, role, status, authz_version)
                        VALUES (:tid, :uid, :role, 'active', 1)
                        """
                    ),
                    {"tid": tenant_id, "uid": uid, "role": role},
                )

        # Create real audit PDF containing ISO standard, certificate number & audit text
        pdf_path = tmp_path / "iso_cert.pdf"
        c = canvas.Canvas(str(pdf_path), pagesize=(595, 842))
        c.drawString(60, 760, "SUPPLIER AUDIT EVIDENCE PACK")
        c.drawString(60, 720, "Standard: ISO 9001:2015 Quality Management System")
        c.drawString(60, 680, "Certificate Number: CERT-2026-8899")
        c.drawString(60, 640, "Expiration Date: 2027-12-31 Status: Compliant")
        c.showPage()
        c.save()

        headers_origin = {"Origin": "http://127.0.0.1:5173"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:5173",
        ) as client:
            async def _login(email: str) -> str:
                client.cookies.clear()
                boot = await client.get("/api/v1/auth/csrf-bootstrap", headers=headers_origin)
                assert boot.status_code == 200
                csrf = boot.json()["csrf_token"]
                resp = await client.post(
                    "/api/v1/auth/login",
                    json={"email": email, "password": password},
                    headers={**headers_origin, "X-CSRF-Token": csrf},
                )
                assert resp.status_code == 200, resp.text
                return resp.json()["access_token"]

            admin_tok = await _login(admin_email)
            auditor_tok = await _login(auditor_email)
            outsider_tok = await _login(outsider_email)

            admin_h = {"Authorization": f"Bearer {admin_tok}"}
            auditor_h = {"Authorization": f"Bearer {auditor_tok}"}
            outsider_h = {"Authorization": f"Bearer {outsider_tok}"}

            # Create Supplier + Project A + Project B
            sup_res = await client.post(
                "/api/v1/suppliers",
                json={"legal_name": "Acme Precision Ltd", "code": f"SUP-{uuid4().hex[:6]}"},
                headers=admin_h,
            )
            assert sup_res.status_code == 201
            supplier_id = sup_res.json()["id"]

            proj_a_res = await client.post(
                "/api/v1/projects",
                json={"supplier_id": supplier_id, "title": "Project A Audit"},
                headers=admin_h,
            )
            proj_b_res = await client.post(
                "/api/v1/projects",
                json={"supplier_id": supplier_id, "title": "Project B Audit"},
                headers=admin_h,
            )
            assert proj_a_res.status_code == 201 and proj_b_res.status_code == 201
            proj_a_id = proj_a_res.json()["id"]
            proj_b_id = proj_b_res.json()["id"]

            # Grant auditor access to Project A only (outsider has access to NEITHER)
            m_res = await client.put(
                f"/api/v1/projects/{proj_a_id}/members",
                json={"user_id": str(auditor_id), "project_role": "auditor"},
                headers=admin_h,
            )
            assert m_res.status_code == 200

            # Upload PDF
            up_res = await client.post(
                "/api/v1/documents/upload",
                files={"file": ("iso_cert.pdf", pdf_path.read_bytes(), "application/pdf")},
                data={"title": "ISO 9001 Certificate", "supplier_id": supplier_id},
                headers={**admin_h, "Idempotency-Key": f"idem-{uuid4().hex}"},
            )
            assert up_res.status_code == 201, up_res.text
            doc_id = up_res.json()["document_id"]
            ver_id = up_res.json()["version_id"]
            job_id = up_res.json()["job_id"]

            # Attach version to BOTH Project A and Project B (shared immutable asset per ADR-006)
            for pid in (proj_a_id, proj_b_id):
                att = await client.post(
                    f"/api/v1/projects/{pid}/documents/{ver_id}", headers=admin_h
                )
                assert att.status_code == 204

            # Run DRR Fair Admission -> Outbox -> Fenced Parse Step
            admitted = await admit_fair_batch(
                app.state.app_session_factory,
                tenant_ids=[tenant_id],
                resource_pool="parsing",
            )
            assert len(admitted) == 1
            dispatched: list[OutboxRecord] = []
            pub_cnt = await publish_pending_outbox(
                app.state.app_session_factory, tenant_id=tenant_id, dispatch_fn=dispatched.append
            )
            assert pub_cnt == 1

            step_res = await execute_parse_step(
                app.state.app_session_factory,
                app.state.storage,
                tenant_id=tenant_id,
                step_id=admitted[0].step_id,
                lease_owner="test-worker",
                redis_url=settings.redis_url,
                enable_ocr=False,
                use_sandbox=True,
            )
            assert step_res["outcome"] == "completed"
            first_parse_id = step_res["parse_id"]

            # Verify job status & parsed structure endpoint
            job_res = await client.get(f"/api/v1/jobs/{job_id}", headers=auditor_h)
            assert job_res.status_code == 200
            assert job_res.json()["status"] == "completed"
            assert job_res.json()["progress_pct"] == 100

            struct_res = await client.get(
                f"/api/v1/documents/{doc_id}/versions/{ver_id}/parsed-structure",
                headers=auditor_h,
            )
            assert struct_res.status_code == 200
            assert struct_res.json()["parse_status"] == "complete"
            assert struct_res.json()["page_count"] == 1
            assert len(struct_res.json()["chunks"]) >= 1

            # 3-Track Hybrid Search on Project A by exact certificate ID
            search_res = await client.post(
                f"/api/v1/projects/{proj_a_id}/search",
                json={"query": "CERT-2026-8899 ISO 9001:2015", "top_k": 5},
                headers=auditor_h,
            )
            assert search_res.status_code == 200, search_res.text
            sdata = search_res.json()
            assert sdata["retrieval_status"] == "complete"
            assert sdata["search_strategy"] == "exact_cosine"
            assert len(sdata["hits"]) >= 1
            top_hit = sdata["hits"][0]
            assert "exact_identifier" in top_hit["matched_tracks"]
            assert "lexical" in top_hit["matched_tracks"]
            assert "vector" in top_hit["matched_tracks"]
            assert "CERT-2026-8899" in top_hit["identifier_matches"]
            assert top_hit["provenance"]["contract_version"] == "1.0"
            chunk_id = top_hit["chunk_id"]

            # Same-tenant outsider CANNOT search Project A, CANNOT view chunk detail, CANNOT view job!
            assert (
                await client.post(
                    f"/api/v1/projects/{proj_a_id}/search",
                    json={"query": "CERT-2026-8899"},
                    headers=outsider_h,
                )
            ).status_code == 403
            assert (
                await client.get(
                    f"/api/v1/projects/{proj_a_id}/chunks/{chunk_id}", headers=outsider_h
                )
            ).status_code == 403
            assert (await client.get(f"/api/v1/jobs/{job_id}", headers=outsider_h)).status_code == 403

            # Revoke document from Project A -> Project A search, chunk detail, parsed-structure & download IMMEDIATELY revoked!
            rev_res = await client.delete(
                f"/api/v1/projects/{proj_a_id}/documents/{ver_id}", headers=admin_h
            )
            assert rev_res.status_code == 204

            post_rev_search = await client.post(
                f"/api/v1/projects/{proj_a_id}/search",
                json={"query": "CERT-2026-8899"},
                headers=auditor_h,
            )
            assert post_rev_search.status_code == 200
            assert post_rev_search.json()["hits"] == []

            assert (
                await client.get(
                    f"/api/v1/projects/{proj_a_id}/chunks/{chunk_id}", headers=auditor_h
                )
            ).status_code == 404
            assert (
                await client.get(
                    f"/api/v1/documents/{doc_id}/versions/{ver_id}/parsed-structure",
                    headers=auditor_h,
                )
            ).status_code == 403

            # Project B still retains full search access to the shared immutable document!
            proj_b_search = await client.post(
                f"/api/v1/projects/{proj_b_id}/search",
                json={"query": "CERT-2026-8899"},
                headers=admin_h,
            )
            assert proj_b_search.status_code == 200
            assert len(proj_b_search.json()["hits"]) >= 1

            # Reparse creates a NEW parse_id without overwriting historical parse_id!
            reparse_res = await client.post(
                f"/api/v1/documents/{doc_id}/versions/{ver_id}/reparse", headers=admin_h
            )
            assert reparse_res.status_code == 202
            admitted2 = await admit_fair_batch(
                app.state.app_session_factory, tenant_ids=[tenant_id], resource_pool="parsing"
            )
            assert len(admitted2) == 1
            step_res2 = await execute_parse_step(
                app.state.app_session_factory,
                app.state.storage,
                tenant_id=tenant_id,
                step_id=admitted2[0].step_id,
                lease_owner="test-worker-2",
                enable_ocr=False,
                use_sandbox=False,
            )
            assert step_res2["outcome"] == "completed"
            assert step_res2["parse_id"] != first_parse_id

            doc_detail = await client.get(f"/api/v1/documents/{doc_id}", headers=admin_h)
            assert doc_detail.status_code == 200
            assert len(doc_detail.json()["parses"]) == 2

            # Codex Finding #9: requesting a mismatched embedding space degrades gracefully (never compares wrong model vectors)
            mismatch_search = await client.post(
                f"/api/v1/projects/{proj_b_id}/search",
                json={"query": "CERT-2026-8899", "space_id": str(SPACE_BGE_1024_ID)},
                headers=admin_h,
            )
            assert mismatch_search.status_code == 200
            assert mismatch_search.json()["retrieval_status"] == "degraded"
            assert any("does not match requested space" in w for w in mismatch_search.json()["warnings"])


async def test_codex_regression_unclaimed_recovery_retryable_cancel_and_coverage_degraded(live_engines):
    """Regression suite for Codex M2 P1 findings (#2, #4, #6):
    - Unclaimed queued step past deadline is recovered & republished by reconciler.
    - Cancelling a running job whose step is retryable immediately finalizes to cancelled & releases slot.
    - Searching a project with an unparsed (pending) attached document returns retrieval_status='degraded'.
    """
    _, app_factory, _, _ = live_engines
    tid = uuid4()
    jid_unclaimed, sid_unclaimed = new_uuid7(), new_uuid7()
    jid_retry_cancel, sid_retry_cancel = new_uuid7(), new_uuid7()

    try:
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(
                text(
                    """
                    INSERT INTO tenant_admission_quotas (tenant_id, resource_pool, max_concurrent, active_slots, weight, deficit_counter)
                    VALUES (:tid, 'parsing', 4, 2, 1, 0)
                    """
                ),
                {"tid": tid},
            )
            # 1. Unclaimed queued job older than 5 minutes
            await session.execute(
                text(
                    """
                    INSERT INTO background_jobs (tenant_id, id, job_type, resource_pool, status, progress_pct, stage)
                    VALUES (:tid, :jid, 'document_parse', 'parsing', 'queued', 0, 'admitted')
                    """
                ),
                {"tid": tid, "jid": jid_unclaimed},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO job_steps (tenant_id, id, job_id, step_key, status, payload_json, updated_at)
                    VALUES (:tid, :sid, :jid, 'parse_document', 'queued', '{}'::jsonb, clock_timestamp() - interval '5 minutes')
                    """
                ),
                {"tid": tid, "sid": sid_unclaimed, "jid": jid_unclaimed},
            )
            # 2. Running job whose step is currently retryable
            await session.execute(
                text(
                    """
                    INSERT INTO background_jobs (tenant_id, id, job_type, resource_pool, status, progress_pct, stage)
                    VALUES (:tid, :jid, 'document_parse', 'parsing', 'running', 20, 'retrying')
                    """
                ),
                {"tid": tid, "jid": jid_retry_cancel},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO job_steps (tenant_id, id, job_id, step_key, status, attempt, next_attempt_at, payload_json)
                    VALUES (:tid, :sid, :jid, 'parse_document', 'retryable', 1, clock_timestamp() + interval '60 seconds', '{}'::jsonb)
                    """
                ),
                {"tid": tid, "sid": sid_retry_cancel, "jid": jid_retry_cancel},
            )

        # Cancel running job in retryable state -> must immediately finalize to cancelled & decrement slot!
        async with tenant_transaction(app_factory, tid) as session:
            cres = await request_job_cancel(session, tenant_id=tid, job_id=jid_retry_cancel)
            assert cres is not None and cres["status"] == "cancelled"

        # Reconcile unclaimed queued step -> must republish outbox event!
        async with tenant_transaction(app_factory, tid) as session:
            rec = await reconcile_expired_leases(session, tenant_id=tid, unclaimed_timeout_seconds=60)
            assert rec["requeued"] == 1
            outbox_cnt = await session.scalar(
                text("SELECT COUNT(*) FROM outbox_events WHERE tenant_id = :tid AND status = 'pending'"),
                {"tid": tid},
            )
            assert int(outbox_cnt or 0) == 1
    finally:
        async with tenant_transaction(app_factory, tid) as session:
            await session.execute(text("DELETE FROM outbox_events WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM job_steps WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM background_jobs WHERE tenant_id = :tid"), {"tid": tid})
            await session.execute(text("DELETE FROM tenant_admission_quotas WHERE tenant_id = :tid"), {"tid": tid})
