"""Scoped 3-track hybrid search and authorized chunk detail routes (ADR-006)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal
from app.modules.rag.ask_service import (
    AskEvidenceRequest,
    AskEvidenceResponse,
    ask_project_evidence,
)
from app.modules.rag.schemas import (
    ChunkDetailResponse,
    HybridSearchRequest,
    HybridSearchResponse,
)
from app.modules.rag.search_service import get_authorized_chunk_detail, hybrid_search_project

router = APIRouter(prefix="/api/v1/projects", tags=["rag"])


def _deps(request: Request):
    factory = getattr(request.app.state, "app_session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="RAG service dependencies unavailable")
    embedding_port = getattr(request.app.state, "embedding_port", None)
    reranker_port = getattr(request.app.state, "reranker_port", None)
    return factory, embedding_port, reranker_port


@router.post("/{project_id}/search", response_model=HybridSearchResponse)
async def post_project_search(
    project_id: UUID,
    payload: HybridSearchRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory, embedding_port, reranker_port = _deps(request)
    return await hybrid_search_project(
        factory,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        payload=payload,
        embedding_port=embedding_port,
        reranker_port=reranker_port,
    )


@router.get("/{project_id}/chunks/{chunk_id}", response_model=ChunkDetailResponse)
async def get_project_chunk_detail(
    project_id: UUID,
    chunk_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory, _, _ = _deps(request)
    return await get_authorized_chunk_detail(
        factory,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        chunk_id=chunk_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
    )


@router.post("/{project_id}/ask", response_model=AskEvidenceResponse)
async def post_project_ask(
    project_id: UUID,
    payload: AskEvidenceRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    factory, embedding_port, reranker_port = _deps(request)
    return await ask_project_evidence(
        factory,
        tenant_id=principal.tenant_id,
        project_id=project_id,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        payload=payload,
        embedding_port=embedding_port,
        reranker_port=reranker_port,
    )
