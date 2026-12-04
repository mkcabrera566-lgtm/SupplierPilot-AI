"""Grounded Evidence Q&A over 3-track hybrid search with clickable PDF coordinate citations."""

from __future__ import annotations

import re
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.rag.schemas import HybridSearchRequest, SearchHitItem
from app.modules.rag.search_service import hybrid_search_project

_DATE_RE = re.compile(r"\b(?:19|20)\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?\b")
_ID_RE = re.compile(r"\b(?:ISO|IATF|CERT|NO|GB|IEC|Contract|HT)[-\s]?\d[\w.-]{2,20}\b", re.IGNORECASE)
_RISK_WORDS = ("过期", "失效", "处罚", "违约", "超标", "不符合", "冲突", "expired", "revoked", "failed", "non-compliant")


class AskEvidenceRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)
    top_k: int = Field(default=6, ge=1, le=12)


class AskCitationItem(BaseModel):
    index: int
    chunk_id: UUID
    document_id: UUID
    document_version_id: UUID
    original_filename: str
    page_no: int | None = None
    source_type: str
    excerpt: str
    provenance: dict
    score: float


class AskEvidenceResponse(BaseModel):
    question: str
    answer: str
    key_dates: list[str] = Field(default_factory=list)
    key_identifiers: list[str] = Field(default_factory=list)
    risk_signals: list[str] = Field(default_factory=list)
    retrieval_status: str
    citations: list[AskCitationItem] = Field(default_factory=list)


def _extract_page(prov: dict) -> int | None:
    if not isinstance(prov, dict):
        return None
    p = prov.get("page") or prov.get("page_no")
    try:
        return int(p) if p is not None else None
    except (TypeError, ValueError):
        return None


async def ask_project_evidence(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: AskEvidenceRequest,
    embedding_port,
    reranker_port,
) -> AskEvidenceResponse:
    search_resp = await hybrid_search_project(
        app_session_factory,
        tenant_id=tenant_id,
        project_id=project_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        payload=HybridSearchRequest(query=payload.question, top_k=payload.top_k),
        embedding_port=embedding_port,
        reranker_port=reranker_port,
    )

    hits: list[SearchHitItem] = list(search_resp.hits or [])
    if not hits:
        return AskEvidenceResponse(
            question=payload.question,
            answer="在当前项目已授权文档中未检索到与该问题直接相关的原文证据，建议确认文件已完成解析或换用更精确的证书编号/条款关键词。",
            retrieval_status=search_resp.retrieval_status,
            citations=[],
        )

    citations: list[AskCitationItem] = []
    dates_seen: list[str] = []
    ids_seen: list[str] = []
    risks_seen: list[str] = []
    summary_lines: list[str] = []

    for idx, hit in enumerate(hits[:5], start=1):
        txt = (hit.content or "").strip()
        excerpt = txt[:240] + ("…" if len(txt) > 240 else "")
        page_no = _extract_page(hit.provenance)

        for d in _DATE_RE.findall(txt):
            if d not in dates_seen:
                dates_seen.append(d)
        for ident in _ID_RE.findall(txt):
            norm = ident.strip().upper()
            if norm not in ids_seen:
                ids_seen.append(norm)
        low_txt = txt.lower()
        for rw in _RISK_WORDS:
            if rw in low_txt and rw not in risks_seen:
                risks_seen.append(rw)

        citations.append(
            AskCitationItem(
                index=idx,
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                document_version_id=hit.document_version_id,
                original_filename=hit.original_filename,
                page_no=page_no,
                source_type=hit.source_type,
                excerpt=excerpt,
                provenance=dict(hit.provenance or {}),
                score=float(hit.score),
            )
        )
        loc = f"第 {page_no} 页" if page_no else "正文"
        summary_lines.append(f"[{idx}]《{hit.original_filename}》（{loc}）：{excerpt}")

    header_parts = [f"共定位到 {len(citations)} 处高度相关原文证据"]
    if len(dates_seen) >= 2:
        header_parts.append(f"涉及多个关键日期（{'、'.join(dates_seen[:4])}），请注意核对是否存在跨文档有效期冲突")
    elif len(dates_seen) == 1:
        header_parts.append(f"关键日期：{dates_seen[0]}")
    if ids_seen:
        header_parts.append(f"关联编号：{'、'.join(ids_seen[:4])}")
    if risks_seen:
        header_parts.append(f"检测到潜在风险信号词：{'、'.join(risks_seen[:4])}")

    answer = "；".join(header_parts) + "。\n\n" + "\n".join(summary_lines)
    return AskEvidenceResponse(
        question=payload.question,
        answer=answer,
        key_dates=dates_seen[:6],
        key_identifiers=ids_seen[:6],
        risk_signals=risks_seen[:6],
        retrieval_status=search_resp.retrieval_status,
        citations=citations,
    )
