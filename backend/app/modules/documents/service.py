"""Document upload state machine (UPLOADING -> READY + Outbox) and Range streaming (ADR-004)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import anyio
from fastapi import HTTPException, UploadFile
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db.evidence_access import TENANT_WIDE_ROLES
from app.core.db.tenant import tenant_transaction
from app.core.ids import new_object_id, new_uuid7
from app.modules.documents.ooxml_guard import DocumentValidationError, validate_uploaded_file
from app.modules.documents.ports.storage import (
    StorageObjectNotFoundError,
    StoragePayloadTooLargeError,
    StoragePort,
)
from app.modules.documents.schemas import (
    DocumentDetailResponse,
    DocumentItem,
    DocumentParseSummary,
    DocumentVersionItem,
    ParsedChunkView,
    ParsedStructureResponse,
    ReparseResponse,
    UploadDocumentResponse,
)

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_VERSION_ACCESS_SQL = """
    :tenant_wide OR dv.uploaded_by = :uid OR EXISTS (
        SELECT 1
        FROM project_document_versions pdv
        JOIN audit_projects ap ON ap.tenant_id = pdv.tenant_id AND ap.id = pdv.project_id
        JOIN project_memberships pm
          ON pm.tenant_id = pdv.tenant_id AND pm.project_id = pdv.project_id
        WHERE pdv.tenant_id = dv.tenant_id AND pdv.document_version_id = dv.id
          AND pdv.status = 'active' AND ap.deleted_at IS NULL AND pm.user_id = :uid
    )
"""
_DOCUMENT_ACCESS_SQL = """
    :tenant_wide OR COALESCE(
        (SELECT dv.uploaded_by FROM document_versions dv
         WHERE dv.tenant_id = d.tenant_id AND dv.document_id = d.id AND dv.version_number = 1),
        d.created_by
    ) = :uid OR EXISTS (
        SELECT 1
        FROM document_versions dv
        JOIN project_document_versions pdv
          ON pdv.tenant_id = dv.tenant_id AND pdv.document_version_id = dv.id
        JOIN audit_projects ap ON ap.tenant_id = pdv.tenant_id AND ap.id = pdv.project_id
        JOIN project_memberships pm
          ON pm.tenant_id = pdv.tenant_id AND pm.project_id = pdv.project_id
        WHERE dv.tenant_id = d.tenant_id AND dv.document_id = d.id
          AND pdv.status = 'active' AND ap.deleted_at IS NULL AND pm.user_id = :uid
    )
"""


@dataclass(frozen=True)
class ParsedRange:
    status_code: int
    start: int
    end: int
    total_size: int


def parse_single_range_header(
    range_header: str | None,
    *,
    total_size: int,
    if_range: str | None = None,
    etag: str | None = None,
) -> ParsedRange:
    if total_size <= 0:
        return ParsedRange(status_code=200, start=0, end=-1, total_size=0)
    if not range_header:
        return ParsedRange(status_code=200, start=0, end=total_size - 1, total_size=total_size)
    # If-Range mismatch -> serve full 200 per RFC 9110.
    if if_range and etag and if_range.strip() != etag:
        return ParsedRange(status_code=200, start=0, end=total_size - 1, total_size=total_size)
    # Multi-range explicitly returns full 200 in V1 per ADR-004.
    if "," in range_header:
        return ParsedRange(status_code=200, start=0, end=total_size - 1, total_size=total_size)

    match = _RANGE_RE.match(range_header.strip())
    if not match:
        raise HTTPException(
            status_code=416,
            detail="Invalid Range header",
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    start_s, end_s = match.groups()
    if not start_s and not end_s:
        raise HTTPException(
            status_code=416,
            detail="Empty Range header",
            headers={"Content-Range": f"bytes */{total_size}"},
        )

    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            raise HTTPException(
                status_code=416,
                detail="Unsatisfiable suffix range",
                headers={"Content-Range": f"bytes */{total_size}"},
            )
        start = max(0, total_size - suffix)
        end = total_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else total_size - 1
        if start >= total_size or end < start:
            raise HTTPException(
                status_code=416,
                detail="Range not satisfiable",
                headers={"Content-Range": f"bytes */{total_size}"},
            )
        end = min(end, total_size - 1)
    return ParsedRange(status_code=206, start=start, end=end, total_size=total_size)


def sanitize_filename(filename: str) -> str:
    base = Path(filename).name
    cleaned = re.sub(r"[^a-zA-Z0-9._\-\u4e00-\u9fff ]+", "_", base).strip()
    return cleaned[:180] or "document.bin"


async def upload_document(
    app_session_factory,
    storage: StoragePort,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    file: UploadFile,
    title: str | None,
    supplier_id: UUID | None,
    doc_type: str | None,
    document_id: UUID | None,
    idempotency_key: str | None,
    max_bytes: int,
    request_id: str | None,
) -> UploadDocumentResponse:
    original_filename = sanitize_filename(file.filename or "upload.bin")

    # Check idempotency replay before reading file if key already published.
    if idempotency_key:
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            existing = (
                await session.execute(
                    text(
                        """
                        SELECT dv.id, dv.document_id, dv.version_number, dv.byte_size,
                               dv.content_sha256, dv.detected_mime, dv.upload_status,
                               j.id AS job_id
                        FROM document_versions dv
                        LEFT JOIN LATERAL (
                            SELECT bj.id
                            FROM background_jobs bj
                            WHERE bj.tenant_id = dv.tenant_id
                              AND bj.job_type = 'document_parse'
                              AND bj.resource_id = dv.id
                            ORDER BY bj.created_at DESC, bj.id DESC
                            LIMIT 1
                        ) j ON true
                        WHERE dv.tenant_id = :tid AND dv.idempotency_key = :ikey
                          AND dv.uploaded_by = :uid
                          AND (CAST(:did AS uuid) IS NULL OR dv.document_id = :did)
                        ORDER BY dv.created_at DESC
                        LIMIT 1
                        """
                    ),
                    {"tid": tenant_id, "ikey": idempotency_key, "uid": actor_user_id, "did": document_id},
                )
            ).mappings().one_or_none()
            if existing and existing["upload_status"] == "ready":
                if document_id is not None:
                    await _assert_document_append_access(
                        session,
                        tenant_id=tenant_id,
                        document_id=document_id,
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                    )
                return UploadDocumentResponse(
                    document_id=existing["document_id"],
                    version_id=existing["id"],
                    version_number=existing["version_number"],
                    byte_size=existing["byte_size"],
                    content_sha256_hex=bytes(existing["content_sha256"]).hex(),
                    detected_mime=existing["detected_mime"] or "application/octet-stream",
                    upload_status=existing["upload_status"],
                    job_id=existing["job_id"],
                )

    tmp_path: Path | None = None
    try:
        # 1. Stream upload to isolated temporary file while counting ACTUAL bytes (never trust Content-Length).
        hasher = hashlib.sha256()
        total_bytes = 0
        with tempfile.NamedTemporaryFile(prefix="sp-stage-", suffix=".tmp", delete=False) as tmp:
            tmp_path = Path(tmp.name)
            while True:
                chunk = await file.read(65536)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds maximum allowed size of {max_bytes} bytes",
                    )
                hasher.update(chunk)
                tmp.write(chunk)
            tmp.flush()

        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="Empty file upload is not allowed")

        # 2. Validate extension, magic bytes, and OOXML ZIP-bomb/XXE guard in bounded threadpool.
        try:
            detected_mime = await anyio.to_thread.run_sync(
                validate_uploaded_file, tmp_path, original_filename
            )
        except DocumentValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        sha256_digest = hasher.digest()
        object_id = new_object_id()
        version_id = new_uuid7()

        # 3. Create UPLOADING database record with immutable unique key and upload lease.
        lease_until = datetime.now(UTC) + timedelta(minutes=15)
        try:
            async with tenant_transaction(app_session_factory, tenant_id) as session:
                if supplier_id is not None:
                    sup = await session.scalar(
                        text(
                            """
                            SELECT id FROM suppliers
                            WHERE tenant_id = :tid AND id = :sid AND deleted_at IS NULL
                            FOR SHARE
                            """
                        ),
                        {"tid": tenant_id, "sid": supplier_id},
                    )
                    if sup is None:
                        raise HTTPException(status_code=404, detail="Supplier not found")

                if document_id is None:
                    doc_id = new_uuid7()
                    version_number = 1
                    await session.execute(
                        text(
                            """
                            INSERT INTO documents (tenant_id, id, supplier_id, title, doc_type, created_by)
                            VALUES (:tid, :id, :sid, :title, :doc_type, :actor)
                            """
                        ),
                        {
                            "tid": tenant_id,
                            "id": doc_id,
                            "sid": supplier_id,
                            "title": (title or original_filename)[:255],
                            "doc_type": doc_type,
                            "actor": actor_user_id,
                        },
                    )
                else:
                    doc_id = document_id
                    doc_exists = await session.scalar(
                        text(
                            """
                            SELECT id FROM documents
                            WHERE tenant_id = :tid AND id = :did AND deleted_at IS NULL
                            FOR UPDATE
                            """
                        ),
                        {"tid": tenant_id, "did": doc_id},
                    )
                    if doc_exists is None:
                        raise HTTPException(status_code=404, detail="Document not found")
                    await _assert_document_append_access(
                        session,
                        tenant_id=tenant_id,
                        document_id=doc_id,
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                    )
                    max_ver = await session.scalar(
                        text(
                            """
                            SELECT COALESCE(MAX(version_number), 0)
                            FROM document_versions
                            WHERE tenant_id = :tid AND document_id = :did
                            """
                        ),
                        {"tid": tenant_id, "did": doc_id},
                    )
                    version_number = int(max_ver or 0) + 1

                storage_key = f"tenants/{tenant_id}/raw/{doc_id}/v{version_number}/{object_id}"
                dedup_count = int(
                    await session.scalar(
                        text(
                            """
                            SELECT COUNT(*) FROM document_versions
                            WHERE tenant_id = :tid AND content_sha256 = :sha AND upload_status = 'ready'
                            """
                        ),
                        {"tid": tenant_id, "sha": sha256_digest},
                    )
                    or 0
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO document_versions (
                            tenant_id, id, document_id, version_number, object_id, storage_key,
                            original_filename, declared_mime, detected_mime, byte_size,
                            content_sha256, upload_status, upload_lease_until, idempotency_key, uploaded_by
                        )
                        VALUES (
                            :tid, :vid, :did, :ver, :oid, :key,
                            :fname, :decl_mime, :det_mime, :size,
                            :sha, 'uploading', :lease_until, :ikey, :actor
                        )
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "vid": version_id,
                        "did": doc_id,
                        "ver": version_number,
                        "oid": object_id,
                        "key": storage_key,
                        "fname": original_filename,
                        "decl_mime": file.content_type,
                        "det_mime": detected_mime,
                        "size": total_bytes,
                        "sha": sha256_digest,
                        "lease_until": lease_until,
                        "ikey": idempotency_key,
                        "actor": actor_user_id,
                    },
                )
        except IntegrityError as exc:
            # Concurrent idempotency key collision -> return committed version or 409 in-flight.
            if idempotency_key:
                async with tenant_transaction(app_session_factory, tenant_id) as session:
                    existing = (
                        await session.execute(
                            text(
                                """
                                SELECT dv.id, dv.document_id, dv.version_number, dv.byte_size,
                                       dv.content_sha256, dv.detected_mime, dv.upload_status,
                                       j.id AS job_id
                                FROM document_versions dv
                                LEFT JOIN LATERAL (
                                    SELECT bj.id
                                    FROM background_jobs bj
                                    WHERE bj.tenant_id = dv.tenant_id
                                      AND bj.job_type = 'document_parse'
                                      AND bj.resource_id = dv.id
                                    ORDER BY bj.created_at DESC, bj.id DESC
                                    LIMIT 1
                                ) j ON true
                                WHERE dv.tenant_id = :tid AND dv.idempotency_key = :ikey
                                  AND dv.uploaded_by = :uid
                                  AND (CAST(:did AS uuid) IS NULL OR dv.document_id = :did)
                                LIMIT 1
                                """
                            ),
                            {"tid": tenant_id, "ikey": idempotency_key, "uid": actor_user_id, "did": document_id},
                        )
                    ).mappings().one_or_none()
                    if existing and existing["upload_status"] == "ready":
                        if document_id is not None:
                            await _assert_document_append_access(
                                session,
                                tenant_id=tenant_id,
                                document_id=document_id,
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                            )
                        return UploadDocumentResponse(
                            document_id=existing["document_id"],
                            version_id=existing["id"],
                            version_number=existing["version_number"],
                            byte_size=existing["byte_size"],
                            content_sha256_hex=bytes(existing["content_sha256"]).hex(),
                            detected_mime=existing["detected_mime"] or "application/octet-stream",
                            upload_status=existing["upload_status"],
                            job_id=existing["job_id"],
                        )
            raise HTTPException(
                status_code=409, detail="Concurrent upload conflict for Idempotency-Key"
            ) from exc

        # 4. Publish immutable bytes to StoragePort via bounded threadpool.
        def _publish_bytes():
            with tmp_path.open("rb") as fh:
                return storage.put_stream(storage_key, fh, max_bytes=max_bytes)

        try:
            meta = await anyio.to_thread.run_sync(_publish_bytes)
        except StoragePayloadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc

        # 5. Atomically transition UPLOADING -> READY + enqueue pending_admission job (DRR scheduler emits Outbox per ADR-008).
        job_id = new_uuid7()
        step_id = new_uuid7()
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            await session.execute(
                text(
                    """
                    UPDATE document_versions
                    SET upload_status = 'ready', byte_size = :size
                    WHERE tenant_id = :tid AND id = :vid AND upload_status = 'uploading'
                    """
                ),
                {"tid": tenant_id, "vid": version_id, "size": meta.byte_size},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO background_jobs (
                        tenant_id, id, job_type, resource_pool, resource_id, status, progress_pct, stage
                    )
                    VALUES (
                        :tid, :jid, 'document_parse', 'parsing', :vid, 'pending_admission', 0, 'pending_admission'
                    )
                    """
                ),
                {"tid": tenant_id, "jid": job_id, "vid": version_id},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO job_steps (
                        tenant_id, id, job_id, step_key, status, payload_json
                    )
                    VALUES (
                        :tid, :sid, :jid, 'parse_document', 'queued', CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "tid": tenant_id,
                    "sid": step_id,
                    "jid": job_id,
                    "payload": json.dumps({"document_version_id": str(version_id)}),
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
                        now(), :id, :tid, 'user', :actor,
                        'document.uploaded', 'document_version', :vid, :req_id, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "actor": actor_user_id,
                    "vid": version_id,
                    "req_id": request_id,
                    "payload": json.dumps(
                        {
                            "document_id": str(doc_id),
                            "version_number": version_number,
                            "byte_size": meta.byte_size,
                            "sha256": meta.sha256_hex,
                        }
                    ),
                },
            )

        return UploadDocumentResponse(
            document_id=doc_id,
            version_id=version_id,
            version_number=version_number,
            byte_size=meta.byte_size,
            content_sha256_hex=meta.sha256_hex,
            detected_mime=detected_mime,
            upload_status="ready",
            job_id=job_id,
            dedup_hint_existing_versions=dedup_count,
        )
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


async def _assert_document_append_access(
    session, *, tenant_id: UUID, document_id: UUID, actor_user_id: UUID, actor_role: str
) -> None:
    allowed = await session.scalar(
        text(
            f"""
            SELECT ({_DOCUMENT_ACCESS_SQL})
            FROM documents d
            WHERE d.tenant_id = :tid AND d.id = :did AND d.deleted_at IS NULL
            """
        ),
        {
            "tid": tenant_id,
            "did": document_id,
            "uid": actor_user_id,
            "tenant_wide": actor_role in TENANT_WIDE_ROLES,
        },
    )
    if not allowed:
        raise HTTPException(status_code=403, detail="No authorization to append to this document")


async def list_documents(
    app_session_factory, *, tenant_id: UUID, actor_user_id: UUID, actor_role: str
) -> list[DocumentItem]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT d.id, d.supplier_id, d.title, d.doc_type, d.legal_hold, d.created_at,
                           v.id AS v_id, v.version_number, v.original_filename, v.detected_mime,
                           v.byte_size, v.content_sha256, v.upload_status, v.created_at AS v_created_at,
                           p.id AS parse_id, p.parse_status, p.page_count,
                           j.id AS job_id, j.status AS job_status
                    FROM documents d
                    LEFT JOIN LATERAL (
                        SELECT * FROM document_versions dv
                        WHERE dv.tenant_id = d.tenant_id AND dv.document_id = d.id
                          AND ({_VERSION_ACCESS_SQL})
                        ORDER BY dv.version_number DESC
                        LIMIT 1
                    ) v ON true
                    LEFT JOIN LATERAL (
                        SELECT id, parse_status, page_count
                        FROM document_parses dp
                        WHERE dp.tenant_id = d.tenant_id AND dp.document_version_id = v.id
                        ORDER BY dp.created_at DESC
                        LIMIT 1
                    ) p ON v.id IS NOT NULL
                    LEFT JOIN LATERAL (
                        SELECT id, status
                        FROM background_jobs bj
                        WHERE bj.tenant_id = d.tenant_id
                          AND bj.job_type = 'document_parse'
                          AND bj.resource_id = v.id
                        ORDER BY bj.created_at DESC
                        LIMIT 1
                    ) j ON v.id IS NOT NULL
                    WHERE d.tenant_id = :tid AND d.deleted_at IS NULL
                      AND ({_DOCUMENT_ACCESS_SQL})
                    ORDER BY d.created_at DESC
                    LIMIT 100
                    """
                ),
                {"tid": tenant_id, "uid": actor_user_id, "tenant_wide": actor_role in TENANT_WIDE_ROLES},
            )
        ).mappings().all()
        items: list[DocumentItem] = []
        for row in rows:
            latest = None
            if row["v_id"] is not None:
                latest = DocumentVersionItem(
                    id=row["v_id"],
                    document_id=row["id"],
                    version_number=row["version_number"],
                    original_filename=row["original_filename"],
                    detected_mime=row["detected_mime"],
                    byte_size=row["byte_size"],
                    content_sha256_hex=bytes(row["content_sha256"]).hex(),
                    upload_status=row["upload_status"],
                    created_at=row["v_created_at"],
                    latest_parse_status=row["parse_status"],
                    latest_parse_id=row["parse_id"],
                    page_count=row["page_count"],
                    latest_job_id=row["job_id"],
                    latest_job_status=row["job_status"],
                )
            items.append(
                DocumentItem(
                    id=row["id"],
                    supplier_id=row["supplier_id"],
                    title=row["title"],
                    doc_type=row["doc_type"],
                    legal_hold=row["legal_hold"],
                    created_at=row["created_at"],
                    latest_version=latest,
                )
            )
        return items


async def _verify_version_access(
    session,
    *,
    tenant_id: UUID,
    version_id: UUID,
    uploaded_by: UUID | None,
    actor_user_id: UUID,
    actor_role: str,
) -> None:
    if actor_role in TENANT_WIDE_ROLES or uploaded_by == actor_user_id:
        return
    authorized = await session.scalar(
        text(
            """
            SELECT 1
            FROM project_document_versions pdv
            JOIN audit_projects ap ON ap.tenant_id = pdv.tenant_id AND ap.id = pdv.project_id
            JOIN project_memberships pm
              ON pm.tenant_id = pdv.tenant_id AND pm.project_id = pdv.project_id
            WHERE pdv.tenant_id = :tid
              AND pdv.document_version_id = :vid
              AND pdv.status = 'active'
              AND ap.deleted_at IS NULL
              AND pm.user_id = :uid
            LIMIT 1
            """
        ),
        {"tid": tenant_id, "vid": version_id, "uid": actor_user_id},
    )
    if not authorized:
        raise HTTPException(status_code=403, detail="No authorization to access this document")


async def get_document_detail(
    app_session_factory,
    *,
    tenant_id: UUID,
    document_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> DocumentDetailResponse:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        doc = (
            await session.execute(
                text(
                    """
                    SELECT id, supplier_id, title, doc_type, legal_hold, created_by, created_at
                    FROM documents
                    WHERE tenant_id = :tid AND id = :did AND deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "did": document_id},
            )
        ).mappings().one_or_none()
        if doc is None:
            raise HTTPException(status_code=404, detail="Document not found")

        tenant_wide = actor_role in TENANT_WIDE_ROLES
        access_params = {"tid": tenant_id, "did": document_id, "uid": actor_user_id, "tenant_wide": tenant_wide}
        ver_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT dv.id, dv.document_id, dv.version_number, dv.original_filename,
                           dv.detected_mime, dv.byte_size, dv.content_sha256, dv.upload_status,
                           dv.created_at,
                           p.id AS parse_id, p.parse_status, p.page_count,
                           j.id AS job_id, j.status AS job_status
                    FROM document_versions dv
                    LEFT JOIN LATERAL (
                        SELECT id, parse_status, page_count
                        FROM document_parses dp
                        WHERE dp.tenant_id = dv.tenant_id AND dp.document_version_id = dv.id
                        ORDER BY dp.created_at DESC
                        LIMIT 1
                    ) p ON true
                    LEFT JOIN LATERAL (
                        SELECT id, status
                        FROM background_jobs bj
                        WHERE bj.tenant_id = dv.tenant_id
                          AND bj.job_type = 'document_parse'
                          AND bj.resource_id = dv.id
                        ORDER BY bj.created_at DESC
                        LIMIT 1
                    ) j ON true
                    WHERE dv.tenant_id = :tid AND dv.document_id = :did
                      AND ({_VERSION_ACCESS_SQL})
                    ORDER BY dv.version_number DESC
                    """
                ),
                access_params,
            )
        ).mappings().all()

        if not tenant_wide and doc["created_by"] != actor_user_id and not ver_rows:
            raise HTTPException(status_code=403, detail="No authorization to access this document")

        versions = [
            DocumentVersionItem(
                id=vr["id"],
                document_id=vr["document_id"],
                version_number=vr["version_number"],
                original_filename=vr["original_filename"],
                detected_mime=vr["detected_mime"],
                byte_size=vr["byte_size"],
                content_sha256_hex=bytes(vr["content_sha256"]).hex(),
                upload_status=vr["upload_status"],
                created_at=vr["created_at"],
                latest_parse_status=vr["parse_status"],
                latest_parse_id=vr["parse_id"],
                page_count=vr["page_count"],
                latest_job_id=vr["job_id"],
                latest_job_status=vr["job_status"],
            )
            for vr in ver_rows
        ]

        parse_rows = (
            await session.execute(
                text(
                    f"""
                    SELECT dp.id, dp.parser_name, dp.parser_version, dp.ocr_model_version,
                           dp.parse_status, dp.page_count, dp.warnings_json,
                           dp.created_at, dp.completed_at,
                           (SELECT COUNT(*) FROM document_chunks dc
                            WHERE dc.tenant_id = dp.tenant_id AND dc.parse_id = dp.id) AS chunk_count
                    FROM document_parses dp
                    JOIN document_versions dv
                      ON dv.tenant_id = dp.tenant_id AND dv.id = dp.document_version_id
                    WHERE dp.tenant_id = :tid AND dv.document_id = :did
                      AND ({_VERSION_ACCESS_SQL})
                    ORDER BY dp.created_at DESC
                    LIMIT 20
                    """
                ),
                access_params,
            )
        ).mappings().all()

        parses = [
            DocumentParseSummary(
                parse_id=pr["id"],
                parser_name=str(pr["parser_name"]),
                parser_version=str(pr["parser_version"]),
                ocr_model_version=pr["ocr_model_version"],
                parse_status=str(pr["parse_status"]),
                page_count=int(pr["page_count"] or 0),
                chunk_count=int(pr["chunk_count"] or 0),
                warnings=list(pr["warnings_json"] or []),
                created_at=pr["created_at"],
                completed_at=pr["completed_at"],
            )
            for pr in parse_rows
        ]

        return DocumentDetailResponse(
            id=doc["id"],
            supplier_id=doc["supplier_id"],
            title=str(doc["title"]),
            doc_type=doc["doc_type"],
            legal_hold=bool(doc["legal_hold"]),
            created_at=doc["created_at"],
            versions=versions,
            parses=parses,
        )


async def get_parsed_structure(
    app_session_factory,
    storage: StoragePort,
    *,
    tenant_id: UUID,
    document_id: UUID,
    version_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> ParsedStructureResponse:
    derived_ast_key: str | None = None
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        dv = (
            await session.execute(
                text(
                    """
                    SELECT dv.id, dv.uploaded_by, dv.upload_status
                    FROM document_versions dv
                    JOIN documents d ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    WHERE dv.tenant_id = :tid AND dv.document_id = :did
                      AND dv.id = :vid AND d.deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "did": document_id, "vid": version_id},
            )
        ).mappings().one_or_none()
        if dv is None or dv["upload_status"] != "ready":
            raise HTTPException(status_code=404, detail="Document version not found")

        await _verify_version_access(
            session,
            tenant_id=tenant_id,
            version_id=version_id,
            uploaded_by=dv["uploaded_by"],
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

        dp = (
            await session.execute(
                text(
                    """
                    SELECT id, parser_name, parser_version, ocr_model_version,
                           parse_status, page_count, derived_ast_key, warnings_json
                    FROM document_parses
                    WHERE tenant_id = :tid AND document_version_id = :vid
                    ORDER BY created_at DESC
                    LIMIT 1
                    """
                ),
                {"tid": tenant_id, "vid": version_id},
            )
        ).mappings().one_or_none()

        if dp is None:
            return ParsedStructureResponse(
                document_id=document_id,
                version_id=version_id,
                parse_status="pending",
            )

        derived_ast_key = dp["derived_ast_key"]
        chunk_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, parent_chunk_id, ordinal, node_type, content, provenance_json, ocr_confidence
                    FROM document_chunks
                    WHERE tenant_id = :tid AND parse_id = :pid
                    ORDER BY ordinal ASC
                    LIMIT 500
                    """
                ),
                {"tid": tenant_id, "pid": dp["id"]},
            )
        ).mappings().all()

        chunks = [
            ParsedChunkView(
                chunk_id=r["id"],
                parent_chunk_id=r["parent_chunk_id"],
                ordinal=int(r["ordinal"]),
                node_type=str(r["node_type"]),
                content=str(r["content"]),
                provenance=dict(r["provenance_json"] or {}),
                ocr_confidence=float(r["ocr_confidence"]) if r["ocr_confidence"] is not None else None,
            )
            for r in chunk_rows
        ]
        dp_dict = dict(dp)

    pages: list[dict] = []
    tables: list[dict] = []
    if derived_ast_key:
        with contextlib.suppress(Exception):
            def _read_ast() -> dict:
                ast_size = storage.stat(derived_ast_key)
                if ast_size <= 0:
                    return {}
                stream = storage.open_range_stream(derived_ast_key, start=0, end=ast_size - 1)
                try:
                    raw = b"".join(stream)
                finally:
                    close_fn = getattr(stream, "close", None)
                    if callable(close_fn):
                        close_fn()
                return json.loads(raw.decode("utf-8"))

            ast = await anyio.to_thread.run_sync(_read_ast)
            pages = list(ast.get("pages") or [])
            tables = list(ast.get("tables") or [])

    return ParsedStructureResponse(
        document_id=document_id,
        version_id=version_id,
        parse_id=dp_dict["id"],
        parse_status=str(dp_dict["parse_status"]),
        parser_name=str(dp_dict["parser_name"]),
        parser_version=str(dp_dict["parser_version"]),
        ocr_model_version=dp_dict["ocr_model_version"],
        page_count=int(dp_dict["page_count"] or 0),
        warnings=list(dp_dict["warnings_json"] or []),
        pages=pages,
        tables=tables,
        chunks=chunks,
    )


async def reparse_document_version(
    app_session_factory,
    *,
    tenant_id: UUID,
    document_id: UUID,
    version_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    request_id: str | None,
) -> ReparseResponse:
    """Trigger a new immutable parse_version without mutating historical parses or citations (ADR-005/006)."""
    job_id = new_uuid7()
    step_id = new_uuid7()
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        dv = (
            await session.execute(
                text(
                    """
                    SELECT dv.id, dv.uploaded_by, dv.upload_status
                    FROM document_versions dv
                    JOIN documents d ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    WHERE dv.tenant_id = :tid AND dv.document_id = :did
                      AND dv.id = :vid AND d.deleted_at IS NULL
                    FOR SHARE
                    """
                ),
                {"tid": tenant_id, "did": document_id, "vid": version_id},
            )
        ).mappings().one_or_none()
        if dv is None or dv["upload_status"] != "ready":
            raise HTTPException(status_code=404, detail="Document version not found")

        await _verify_version_access(
            session,
            tenant_id=tenant_id,
            version_id=version_id,
            uploaded_by=dv["uploaded_by"],
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

        await session.execute(
            text(
                """
                INSERT INTO background_jobs (
                    tenant_id, id, job_type, resource_pool, resource_id, status, progress_pct, stage
                )
                VALUES (
                    :tid, :jid, 'document_parse', 'parsing', :vid, 'pending_admission', 0, 'pending_admission'
                )
                """
            ),
            {"tid": tenant_id, "jid": job_id, "vid": version_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO job_steps (
                    tenant_id, id, job_id, step_key, status, payload_json
                )
                VALUES (
                    :tid, :sid, :jid, 'parse_document', 'queued', CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "tid": tenant_id,
                "sid": step_id,
                "jid": job_id,
                "payload": json.dumps({"document_version_id": str(version_id), "reparse": True}),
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
                    now(), :id, :tid, 'user', :actor,
                    'document.reparse_requested', 'document_version', :vid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "vid": version_id,
                "req_id": request_id,
                "payload": json.dumps({"job_id": str(job_id)}),
            },
        )

    return ReparseResponse(
        document_id=document_id,
        version_id=version_id,
        job_id=job_id,
        status="pending_admission",
    )


async def resolve_download_target(
    app_session_factory,
    storage: StoragePort,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    document_id: UUID,
    version_id: UUID,
) -> dict:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT dv.storage_key, dv.original_filename, dv.detected_mime,
                           dv.byte_size, dv.content_sha256, dv.upload_status, dv.uploaded_by
                    FROM document_versions dv
                    JOIN documents d ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    WHERE dv.tenant_id = :tid
                      AND dv.document_id = :did
                      AND dv.id = :vid
                      AND d.deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "did": document_id, "vid": version_id},
            )
        ).mappings().one_or_none()
        if row is None or row["upload_status"] != "ready":
            raise HTTPException(status_code=404, detail="Document version not found")

        await _verify_version_access(
            session,
            tenant_id=tenant_id,
            version_id=version_id,
            uploaded_by=row["uploaded_by"],
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

    try:
        actual_size = await anyio.to_thread.run_sync(storage.stat, row["storage_key"])
    except StorageObjectNotFoundError as exc:
        # ADR-004: READY record missing object -> mark corrupted_missing and block!
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            await session.execute(
                text(
                    """
                    UPDATE document_versions
                    SET upload_status = 'corrupted_missing'
                    WHERE tenant_id = :tid AND id = :vid
                    """
                ),
                {"tid": tenant_id, "vid": version_id},
            )
        raise HTTPException(
            status_code=500, detail="Stored evidence object is missing; flagged corrupted_missing"
        ) from exc

    return {
        "storage_key": row["storage_key"],
        "filename": sanitize_filename(row["original_filename"]),
        "media_type": row["detected_mime"] or "application/octet-stream",
        "byte_size": actual_size,
        "etag": f'"{bytes(row["content_sha256"]).hex()}"',
    }
