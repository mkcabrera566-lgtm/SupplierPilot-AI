"""Document upload, listing, and authenticated single-Range streaming routes."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

from app.modules.documents.ports.storage import StoragePort
from app.modules.documents.schemas import (
    DocumentDetailResponse,
    DocumentItem,
    ParsedStructureResponse,
    ReparseResponse,
    UploadDocumentResponse,
)
from app.modules.documents.service import (
    get_document_detail,
    get_parsed_structure,
    list_documents,
    parse_single_range_header,
    reparse_document_version,
    resolve_download_target,
    upload_document,
)
from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])

_REQUIRE_UPLOAD = Depends(require_roles("tenant_admin", "audit_manager", "auditor"))


def _deps(request: Request) -> tuple[object, StoragePort]:
    factory = getattr(request.app.state, "app_session_factory", None)
    storage = getattr(request.app.state, "storage", None)
    if factory is None or storage is None:
        raise HTTPException(status_code=503, detail="Document service dependencies unavailable")
    return factory, storage


@router.get("", response_model=list[DocumentItem])
async def get_documents(
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory, _ = _deps(request)
    return await list_documents(
        factory, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, actor_role=principal.role
    )


@router.post("/upload", response_model=UploadDocumentResponse, status_code=201)
async def post_upload_document(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_UPLOAD],
    file: Annotated[UploadFile, File(...)],
    title: Annotated[str | None, Form()] = None,
    supplier_id: Annotated[UUID | None, Form()] = None,
    doc_type: Annotated[str | None, Form()] = None,
    document_id: Annotated[UUID | None, Form()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    factory, storage = _deps(request)
    max_bytes = int(request.app.state.settings.max_upload_size_mb) * 1024 * 1024
    return await upload_document(
        factory,
        storage,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        file=file,
        title=title,
        supplier_id=supplier_id,
        doc_type=doc_type,
        document_id=document_id,
        idempotency_key=idempotency_key,
        max_bytes=max_bytes,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/{document_id}/versions/{version_id}/content")
async def get_document_content(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory, storage = _deps(request)
    target = await resolve_download_target(
        factory,
        storage,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        document_id=document_id,
        version_id=version_id,
    )
    parsed = parse_single_range_header(
        request.headers.get("range"),
        total_size=target["byte_size"],
        if_range=request.headers.get("if-range"),
        etag=target["etag"],
    )
    content_length = (
        (parsed.end - parsed.start + 1) if parsed.total_size > 0 else 0
    )

    async def _async_stream():
        iterator = await anyio.to_thread.run_sync(
            lambda: storage.open_range_stream(
                target["storage_key"], start=parsed.start, end=parsed.end
            )
        )
        try:
            while True:
                chunk = await anyio.to_thread.run_sync(next, iterator, None)
                if chunk is None:
                    break
                yield chunk
        finally:
            close_fn = getattr(iterator, "close", None)
            if callable(close_fn):
                await anyio.to_thread.run_sync(close_fn)

    disposition = "inline" if target["media_type"] == "application/pdf" else "attachment"
    encoded_name = quote(target["filename"])
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "ETag": target["etag"],
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded_name}",
    }
    if parsed.status_code == 206:
        headers["Content-Range"] = f"bytes {parsed.start}-{parsed.end}/{parsed.total_size}"

    return StreamingResponse(
        _async_stream(),
        status_code=parsed.status_code,
        media_type=target["media_type"],
        headers=headers,
    )


@router.get("/{document_id}", response_model=DocumentDetailResponse)
async def get_document_by_id(
    document_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory, _ = _deps(request)
    return await get_document_detail(
        factory,
        tenant_id=principal.tenant_id,
        document_id=document_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.get(
    "/{document_id}/versions/{version_id}/parsed-structure",
    response_model=ParsedStructureResponse,
)
async def get_document_parsed_structure(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory, storage = _deps(request)
    return await get_parsed_structure(
        factory,
        storage,
        tenant_id=principal.tenant_id,
        document_id=document_id,
        version_id=version_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.post(
    "/{document_id}/versions/{version_id}/reparse",
    response_model=ReparseResponse,
    status_code=202,
)
async def post_reparse_document_version(
    document_id: UUID,
    version_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_UPLOAD],
):
    factory, _ = _deps(request)
    return await reparse_document_version(
        factory,
        tenant_id=principal.tenant_id,
        document_id=document_id,
        version_id=version_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        request_id=getattr(request.state, "request_id", None),
    )
