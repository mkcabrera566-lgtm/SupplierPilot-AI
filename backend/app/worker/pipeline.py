"""End-to-end fenced document parsing, chunking, identifier extraction & embedding pipeline."""

from __future__ import annotations

import contextlib
import json
import tempfile
from pathlib import Path
from uuid import UUID

import anyio
from sqlalchemy import text

from app.adapters.embeddings.local_hash_embedding import LocalDeterministicEmbeddingAdapter
from app.adapters.parser.subprocess_runner import (
    ParserSandboxError,
    ParserSandboxTimeoutError,
    run_parse_in_sandbox,
)
from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.core.queue.leases import (
    claim_job_step,
    complete_job_step_fenced,
    fail_job_step_fenced,
    heartbeat_job_step,
)
from app.core.queue.sse import publish_job_notification
from app.modules.documents.ports.parser import ParsedDocument
from app.modules.documents.ports.storage import StoragePort
from app.modules.rag.chunker import build_chunks_from_blocks
from app.modules.rag.ports.embedding import EmbeddingPort
from app.modules.rag.search_service import format_pgvector


async def _notify(redis_url: str | None, *, tenant_id: UUID, job_id: UUID, payload: dict) -> None:
    if not redis_url:
        return
    with contextlib.suppress(Exception):
        await publish_job_notification(redis_url, tenant_id=tenant_id, job_id=job_id, payload=payload)


async def _get_job_event_payload(app_session_factory, *, tenant_id: UUID, job_id: UUID) -> dict | None:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id, job_type, resource_pool, resource_id, status,
                           progress_pct, stage, version, cancel_requested,
                           error_code, error_detail, updated_at
                    FROM background_jobs
                    WHERE tenant_id = :tid AND id = :jid
                    """
                ),
                {"tid": tenant_id, "jid": job_id},
            )
        ).mappings().one_or_none()
        if row is None:
            return None
        return {
            "schema_version": "1.0",
            "job_id": str(row["id"]),
            "job_type": str(row["job_type"]),
            "resource_pool": str(row["resource_pool"]),
            "resource_id": str(row["resource_id"]) if row["resource_id"] else None,
            "status": str(row["status"]),
            "progress_pct": int(row["progress_pct"] or 0),
            "stage": str(row["stage"] or ""),
            "version": int(row["version"]),
            "cancel_requested": bool(row["cancel_requested"]),
            "error_code": row["error_code"],
            "error_detail": row["error_detail"],
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }


async def execute_parse_step(
    app_session_factory,
    storage: StoragePort,
    *,
    tenant_id: UUID,
    step_id: UUID,
    lease_owner: str,
    embedding_port: EmbeddingPort | None = None,
    redis_url: str | None = None,
    enable_ocr: bool = False,
    lease_seconds: int = 180,
    parse_timeout_seconds: float = 120.0,
    use_sandbox: bool = True,
) -> dict:
    """Execute one document parse job_step with DB lease fencing & transactional side-effect commit."""
    embedder = embedding_port or LocalDeterministicEmbeddingAdapter()

    # 1. Atomically claim step lease with incremented generation
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        claimed = await claim_job_step(
            session,
            tenant_id=tenant_id,
            step_id=step_id,
            lease_owner=lease_owner,
            lease_seconds=lease_seconds,
        )
        if claimed is None:
            return {"outcome": "skipped_not_claimable", "step_id": str(step_id)}

        version_id = UUID(str(claimed.payload["document_version_id"]))
        dv_row = (
            await session.execute(
                text(
                    """
                    SELECT dv.id, dv.document_id, dv.version_number, dv.storage_key,
                           dv.detected_mime, dv.content_sha256, dv.upload_status
                    FROM document_versions dv
                    JOIN documents d ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    WHERE dv.tenant_id = :tid AND dv.id = :vid AND d.deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "vid": version_id},
            )
        ).mappings().one_or_none()
        if dv_row is None or dv_row["upload_status"] != "ready":
            await fail_job_step_fenced(
                session,
                tenant_id=tenant_id,
                step_id=step_id,
                job_id=claimed.job_id,
                lease_owner=lease_owner,
                generation=claimed.generation,
                error_code="DOCUMENT_NOT_READY",
                error_detail="Document version missing or not in ready state",
            )
            return {"outcome": "failed_not_ready", "job_id": str(claimed.job_id)}

        doc_meta = dict(dv_row)

    # Notify SSE subscribers: running / downloading
    ev = await _get_job_event_payload(app_session_factory, tenant_id=tenant_id, job_id=claimed.job_id)
    if ev:
        await _notify(redis_url, tenant_id=tenant_id, job_id=claimed.job_id, payload=ev)

    tmp_path: Path | None = None
    try:
        # 2. Stream raw immutable bytes from StoragePort into temp staging file
        def _download_to_temp() -> Path:
            suffix = ".bin"
            mime = str(doc_meta["detected_mime"] or "")
            if mime == "application/pdf":
                suffix = ".pdf"
            elif "wordprocessingml" in mime:
                suffix = ".docx"
            elif "spreadsheetml" in mime:
                suffix = ".xlsx"
            elif "ms-excel" in mime:
                suffix = ".xls"

            size = storage.stat(doc_meta["storage_key"])
            with tempfile.NamedTemporaryFile(prefix="sp-parse-in-", suffix=suffix, delete=False) as tf:
                out_path = Path(tf.name)
                if size > 0:
                    stream = storage.open_range_stream(
                        doc_meta["storage_key"], start=0, end=size - 1
                    )
                    try:
                        for chunk in stream:
                            tf.write(chunk)
                    finally:
                        close_fn = getattr(stream, "close", None)
                        if callable(close_fn):
                            close_fn()
                tf.flush()
            return out_path

        tmp_path = await anyio.to_thread.run_sync(_download_to_temp)

        # Heartbeat 20%: parsing
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            alive = await heartbeat_job_step(
                session,
                tenant_id=tenant_id,
                step_id=step_id,
                lease_owner=lease_owner,
                generation=claimed.generation,
                lease_seconds=lease_seconds,
                progress_pct=20,
                stage="parsing_document",
            )
        if not alive:
            return {"outcome": "aborted_fencing_or_cancelled", "job_id": str(claimed.job_id)}

        ev = await _get_job_event_payload(app_session_factory, tenant_id=tenant_id, job_id=claimed.job_id)
        if ev:
            await _notify(redis_url, tenant_id=tenant_id, job_id=claimed.job_id, payload=ev)

        # 3. Execute isolated document parser (+ offline RapidOCR when needed)
        sha_hex = bytes(doc_meta["content_sha256"]).hex()
        if use_sandbox:
            parsed: ParsedDocument = await anyio.to_thread.run_sync(
                lambda: run_parse_in_sandbox(
                    tmp_path,
                    detected_mime=str(doc_meta["detected_mime"]),
                    document_sha256=sha_hex,
                    enable_ocr=enable_ocr,
                    timeout_seconds=parse_timeout_seconds,
                )
            )
        else:
            from app.adapters.parser.dispatcher import DefaultDocumentParser

            parser = DefaultDocumentParser()
            parsed = await anyio.to_thread.run_sync(
                lambda: parser.parse(
                    tmp_path,
                    detected_mime=str(doc_meta["detected_mime"]),
                    document_sha256=sha_hex,
                    enable_ocr=enable_ocr,
                )
            )

        # Heartbeat 60%: chunking & embeddings
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            alive = await heartbeat_job_step(
                session,
                tenant_id=tenant_id,
                step_id=step_id,
                lease_owner=lease_owner,
                generation=claimed.generation,
                lease_seconds=lease_seconds,
                progress_pct=60,
                stage="indexing_chunks",
            )
        if not alive:
            return {"outcome": "aborted_fencing_or_cancelled", "job_id": str(claimed.job_id)}

        ev = await _get_job_event_payload(app_session_factory, tenant_id=tenant_id, job_id=claimed.job_id)
        if ev:
            await _notify(redis_url, tenant_id=tenant_id, job_id=claimed.job_id, payload=ev)

        # 4. Structure-aware chunking, identifier extraction & strict embedding batch verification
        block_dicts = [b.model_dump() for b in parsed.blocks]
        chunks = build_chunks_from_blocks(block_dicts) if parsed.parse_status != "failed" else []
        embeddings = (
            await anyio.to_thread.run_sync(embedder.embed_documents, [c.content for c in chunks])
            if chunks
            else []
        )
        if len(embeddings) != len(chunks):
            raise RuntimeError(
                f"Embedding batch cardinality mismatch: expected {len(chunks)}, got {len(embeddings)}"
            )
        for vec in embeddings:
            if len(vec) != embedder.dimensions:
                raise RuntimeError(
                    f"Embedding vector dimension mismatch: expected {embedder.dimensions}, got {len(vec)}"
                )

        # 5. Store derived AST JSON in StoragePort under derived/ prefix (ADR-004)
        parse_id = new_uuid7()
        derived_key = (
            f"tenants/{tenant_id}/derived/{doc_meta['document_id']}/"
            f"v{doc_meta['version_number']}/{parse_id}.json"
        )
        ast_bytes = parsed.model_dump_json().encode("utf-8")

        def _store_derived():
            import io

            storage.put_stream(derived_key, io.BytesIO(ast_bytes), max_bytes=50 * 1024 * 1024)

        await anyio.to_thread.run_sync(_store_derived)

        # 6. Fenced atomic DB commit: propagate failed parses to job failure (never mask parse failure as completed!)
        if parsed.parse_status == "failed":
            async with tenant_transaction(app_session_factory, tenant_id) as session:
                fail_state = await fail_job_step_fenced(
                    session,
                    tenant_id=tenant_id,
                    step_id=step_id,
                    job_id=claimed.job_id,
                    lease_owner=lease_owner,
                    generation=claimed.generation,
                    error_code="PARSE_FAILED",
                    error_detail="; ".join(parsed.warnings)[:500] or "Document parsing failed",
                )
                if fail_state is None:
                    await session.rollback()
                    return {"outcome": "rejected_stale_fencing_or_cancelled", "job_id": str(claimed.job_id)}
                await session.execute(
                    text(
                        """
                        INSERT INTO document_parses (
                            tenant_id, id, document_version_id, parser_name, parser_version,
                            ocr_model_version, parse_status, page_count, derived_ast_key,
                            warnings_json, completed_at
                        )
                        VALUES (
                            :tid, :pid, :vid, :pname, :pver,
                            :ocr_ver, 'failed', :pages, :ast_key,
                            CAST(:warnings AS jsonb), clock_timestamp()
                        )
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "pid": parse_id,
                        "vid": version_id,
                        "pname": parsed.parser_name,
                        "pver": parsed.parser_version,
                        "ocr_ver": parsed.ocr_model_version,
                        "pages": parsed.page_count,
                        "ast_key": derived_key,
                        "warnings": json.dumps(parsed.warnings),
                    },
                )
            ev = await _get_job_event_payload(app_session_factory, tenant_id=tenant_id, job_id=claimed.job_id)
            if ev:
                await _notify(redis_url, tenant_id=tenant_id, job_id=claimed.job_id, payload=ev)
            return {
                "outcome": "failed",
                "job_id": str(claimed.job_id),
                "parse_id": str(parse_id),
                "parse_status": "failed",
            }

        async with tenant_transaction(app_session_factory, tenant_id) as session:
            committed = await complete_job_step_fenced(
                session,
                tenant_id=tenant_id,
                step_id=step_id,
                job_id=claimed.job_id,
                lease_owner=lease_owner,
                generation=claimed.generation,
                result_json={
                    "parse_id": str(parse_id),
                    "parse_status": parsed.parse_status,
                    "page_count": parsed.page_count,
                    "chunk_count": len(chunks),
                    "derived_ast_key": derived_key,
                },
                final_stage="completed_partial" if parsed.parse_status == "partial" else "completed",
            )
            if not committed:
                # Fencing token lost or cancelled -> rollback cleanly; zero stale rows persisted!
                await session.rollback()
                return {"outcome": "rejected_stale_fencing_or_cancelled", "job_id": str(claimed.job_id)}

            await session.execute(
                text(
                    """
                    INSERT INTO document_parses (
                        tenant_id, id, document_version_id, parser_name, parser_version,
                        ocr_model_version, parse_status, page_count, derived_ast_key,
                        warnings_json, completed_at
                    )
                    VALUES (
                        :tid, :pid, :vid, :pname, :pver,
                        :ocr_ver, :pstatus, :pages, :ast_key,
                        CAST(:warnings AS jsonb), clock_timestamp()
                    )
                    """
                ),
                {
                    "tid": tenant_id,
                    "pid": parse_id,
                    "vid": version_id,
                    "pname": parsed.parser_name,
                    "pver": parsed.parser_version,
                    "ocr_ver": parsed.ocr_model_version,
                    "pstatus": parsed.parse_status,
                    "pages": parsed.page_count,
                    "ast_key": derived_key,
                    "warnings": json.dumps(parsed.warnings),
                },
            )

            for chunk, vec in zip(chunks, embeddings, strict=True):
                await session.execute(
                    text(
                        """
                        INSERT INTO document_chunks (
                            tenant_id, id, document_version_id, parse_id, parent_chunk_id,
                            ordinal, node_type, content, provenance_json, search_tokens,
                            tokenizer_version, ocr_confidence
                        )
                        VALUES (
                            :tid, :cid, :vid, :pid, :parent_id,
                            :ord, :ntype, :content, CAST(:prov AS jsonb), :tokens,
                            :tok_ver, :ocr_conf
                        )
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "cid": chunk.id,
                        "vid": version_id,
                        "pid": parse_id,
                        "parent_id": chunk.parent_chunk_id,
                        "ord": chunk.ordinal,
                        "ntype": chunk.node_type,
                        "content": chunk.content,
                        "prov": json.dumps(chunk.provenance),
                        "tokens": chunk.search_tokens,
                        "tok_ver": chunk.tokenizer_version,
                        "ocr_conf": chunk.ocr_confidence,
                    },
                )
                for ident in chunk.identifiers:
                    await session.execute(
                        text(
                            """
                            INSERT INTO document_identifiers (
                                tenant_id, id, document_version_id, chunk_id,
                                id_type, raw_value, normalized_value, provenance_json
                            )
                            VALUES (
                                :tid, :iid, :vid, :cid,
                                :itype, :raw, :norm, CAST(:prov AS jsonb)
                            )
                            """
                        ),
                        {
                            "tid": tenant_id,
                            "iid": new_uuid7(),
                            "vid": version_id,
                            "cid": chunk.id,
                            "itype": ident.id_type,
                            "raw": ident.raw_value[:200],
                            "norm": ident.normalized_value[:200],
                            "prov": json.dumps(chunk.provenance),
                        },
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
                        "cid": chunk.id,
                        "sid": embedder.space_id,
                        "vec": format_pgvector(vec),
                    },
                )

            await session.execute(
                text(
                    """
                    INSERT INTO audit_events (
                        occurred_at, id, tenant_id, actor_type, actor_id,
                        action, target_type, target_id, request_id, payload_json
                    )
                    VALUES (
                        now(), :id, :tid, 'worker', NULL,
                        'document.parsed', 'document_version', :vid, NULL, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "vid": version_id,
                    "payload": json.dumps(
                        {
                            "parse_id": str(parse_id),
                            "parse_status": parsed.parse_status,
                            "page_count": parsed.page_count,
                            "chunk_count": len(chunks),
                            "space_id": str(embedder.space_id),
                        }
                    ),
                },
            )

        ev = await _get_job_event_payload(app_session_factory, tenant_id=tenant_id, job_id=claimed.job_id)
        if ev:
            await _notify(redis_url, tenant_id=tenant_id, job_id=claimed.job_id, payload=ev)

        return {
            "outcome": "completed",
            "job_id": str(claimed.job_id),
            "parse_id": str(parse_id),
            "parse_status": parsed.parse_status,
            "chunk_count": len(chunks),
        }

    except (ParserSandboxTimeoutError, ParserSandboxError, Exception) as exc:  # noqa: BLE001
        err_code = (
            "PARSER_TIMEOUT"
            if isinstance(exc, ParserSandboxTimeoutError)
            else "PARSER_ERROR"
        )
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            await fail_job_step_fenced(
                session,
                tenant_id=tenant_id,
                step_id=step_id,
                job_id=claimed.job_id,
                lease_owner=lease_owner,
                generation=claimed.generation,
                error_code=err_code,
                error_detail=f"{type(exc).__name__}: {exc}",
            )
        ev = await _get_job_event_payload(app_session_factory, tenant_id=tenant_id, job_id=claimed.job_id)
        if ev:
            await _notify(redis_url, tenant_id=tenant_id, job_id=claimed.job_id, payload=ev)
        return {"outcome": "failed", "job_id": str(claimed.job_id), "error_code": err_code}
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
