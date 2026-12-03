"""Document upload state machine (UPLOADING -> READY + Outbox) and Range streaming (ADR-004)."""

from __future__ import annotations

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

from app.core.db.tenant import tenant_transaction
from app.core.ids import new_object_id, new_uuid7
from app.modules.documents.ooxml_guard import DocumentValidationError, validate_uploaded_file
from app.modules.documents.ports.storage import (
    StorageObjectNotFoundError,
    StoragePayloadTooLargeError,
    StoragePort,
)
from app.modules.documents.schemas import (
    DocumentItem,
    DocumentVersionItem,
    UploadDocumentResponse,
)

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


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
                        SELECT id, document_id, version_number, byte_size,
                               content_sha256, detected_mime, upload_status
                        FROM document_versions
                        WHERE tenant_id = :tid AND idempotency_key = :ikey
                        ORDER BY created_at DESC
                        LIMIT 1
                        """
                    ),
                    {"tid": tenant_id, "ikey": idempotency_key},
                )
            ).mappings().one_or_none()
            if existing and existing["upload_status"] == "ready":
                return UploadDocumentResponse(
                    document_id=existing["document_id"],
                    version_id=existing["id"],
                    version_number=existing["version_number"],
                    byte_size=existing["byte_size"],
                    content_sha256_hex=bytes(existing["content_sha256"]).hex(),
                    detected_mime=existing["detected_mime"] or "application/octet-stream",
                    upload_status=existing["upload_status"],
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
                                SELECT id, document_id, version_number, byte_size,
                                       content_sha256, detected_mime, upload_status
                                FROM document_versions
                                WHERE tenant_id = :tid AND idempotency_key = :ikey
                                LIMIT 1
                                """
                            ),
                            {"tid": tenant_id, "ikey": idempotency_key},
                        )
                    ).mappings().one_or_none()
                    if existing and existing["upload_status"] == "ready":
                        return UploadDocumentResponse(
                            document_id=existing["document_id"],
                            version_id=existing["id"],
                            version_number=existing["version_number"],
                            byte_size=existing["byte_size"],
                            content_sha256_hex=bytes(existing["content_sha256"]).hex(),
                            detected_mime=existing["detected_mime"] or "application/octet-stream",
                            upload_status=existing["upload_status"],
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

        # 5. Atomically transition UPLOADING -> READY + create background_job + Outbox + audit_events.
        job_id = new_uuid7()
        step_id = new_uuid7()
        outbox_id = new_uuid7()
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
                        :tid, :jid, 'document_parse', 'parsing', :vid, 'pending_admission', 0, 'queued'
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
                    INSERT INTO outbox_events (
                        tenant_id, id, event_type, target_queue, payload_json, status
                    )
                    VALUES (
                        :tid, :oid, 'document.parse_requested', 'parsing', CAST(:payload AS jsonb), 'pending'
                    )
                    """
                ),
                {
                    "tid": tenant_id,
                    "oid": outbox_id,
                    "payload": json.dumps(
                        {"job_id": str(job_id), "step_id": str(step_id), "version_id": str(version_id)}
                    ),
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


async def list_documents(app_session_factory, *, tenant_id: UUID) -> list[DocumentItem]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT d.id, d.supplier_id, d.title, d.doc_type, d.legal_hold, d.created_at,
                           v.id AS v_id, v.version_number, v.original_filename, v.detected_mime,
                           v.byte_size, v.content_sha256, v.upload_status, v.created_at AS v_created_at
                    FROM documents d
                    LEFT JOIN LATERAL (
                        SELECT * FROM document_versions dv
                        WHERE dv.tenant_id = d.tenant_id AND dv.document_id = d.id
                        ORDER BY dv.version_number DESC
                        LIMIT 1
                    ) v ON true
                    WHERE d.tenant_id = :tid AND d.deleted_at IS NULL
                    ORDER BY d.created_at DESC
                    LIMIT 100
                    """
                ),
                {"tid": tenant_id},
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


_TENANT_WIDE_DOC_ROLES = frozenset({"tenant_admin", "audit_manager"})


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

        # Resource-level authorization (ADR-004, ADR-006):
        # tenant_admin / audit_manager / uploader OR active project_membership + active project_document_versions link.
        if actor_role not in _TENANT_WIDE_DOC_ROLES and row["uploaded_by"] != actor_user_id:
            authorized = await session.scalar(
                text(
                    """
                    SELECT 1
                    FROM project_document_versions pdv
                    JOIN project_memberships pm
                      ON pm.tenant_id = pdv.tenant_id AND pm.project_id = pdv.project_id
                    WHERE pdv.tenant_id = :tid
                      AND pdv.document_version_id = :vid
                      AND pdv.status = 'active'
                      AND pm.user_id = :uid
                    LIMIT 1
                    """
                ),
                {"tid": tenant_id, "vid": version_id, "uid": actor_user_id},
            )
            if not authorized:
                raise HTTPException(status_code=403, detail="No authorization to access this document")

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
