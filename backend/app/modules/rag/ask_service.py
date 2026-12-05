"""Grounded Evidence Retrieval Summary over 3-track hybrid search with clickable PDF citations."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.evidence_extract import (
    ExtractedDateFact,
    detect_date_role_conflicts,
    extract_date_facts,
    extract_identifiers,
    extract_risk_signals,
)
from app.modules.rag.schemas import HybridSearchRequest, SearchHitItem
from app.modules.rag.search_service import hybrid_search_project

_ROLE_CN = {
    "expiry_date": "到期/有效期日",
    "issued_date": "签发日",
    "effective_date": "生效日",
    "other_date": "相关日期",
}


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
    answer_mode: Literal["extractive_summary", "abstained"] = "extractive_summary"
    key_dates: list[str] = Field(default_factory=list)
    key_identifiers: list[str] = Field(default_factory=list)
    risk_signals: list[str] = Field(default_factory=list)
    conflict_alerts: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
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
    warnings = list(search_resp.warnings or [])
    if not hits:
        reason = (
            "当前项目存在未完成解析或解析失败的文档，暂无法确认结论。"
            if search_resp.retrieval_status != "complete"
            else "在当前项目已授权文档中未检索到与该问题直接相关的原文证据，建议换用更精确的证书编号或条款关键词。"
        )
        return AskEvidenceResponse(
            question=payload.question,
            answer=reason,
            answer_mode="abstained",
            warnings=warnings,
            retrieval_status=search_resp.retrieval_status,
            citations=[],
        )

    citations: list[AskCitationItem] = []
    all_date_facts: list[ExtractedDateFact] = []
    dates_seen: list[str] = []
    ids_seen: list[str] = []
    risks_seen: list[str] = []
    summary_lines: list[str] = []

    for idx, hit in enumerate(hits[:5], start=1):
        txt = (hit.content or "").strip()
        excerpt = txt[:240] + ("…" if len(txt) > 240 else "")
        page_no = _extract_page(hit.provenance)

        for df in extract_date_facts(txt):
            all_date_facts.append(df)
            label = f"{_ROLE_CN.get(df.role, '日期')} {df.normalized}"
            if label not in dates_seen:
                dates_seen.append(label)
        for ident in extract_identifiers(txt):
            if ident not in ids_seen:
                ids_seen.append(ident)
        for rw in extract_risk_signals(txt):
            if rw not in risks_seen:
                risks_seen.append(rw)

        source_type = str((hit.provenance or {}).get("source_type") or hit.node_type or "native_text")
        citations.append(
            AskCitationItem(
                index=idx,
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                document_version_id=hit.document_version_id,
                original_filename=hit.original_filename,
                page_no=page_no,
                source_type=source_type,
                excerpt=excerpt,
                provenance=dict(hit.provenance or {}),
                score=float(hit.rrf_score),
            )
        )
        loc = f"第 {page_no} 页" if page_no else "正文"
        summary_lines.append(f"[{idx}]《{hit.original_filename}》（{loc}）：{excerpt}")

    conflict_alerts = detect_date_role_conflicts(all_date_facts)
    header_parts = [f"证据检索摘要：在已授权文档中定位到 {len(citations)} 处相关原文片段"]
    if dates_seen:
        header_parts.append(f"提取关键日期：{'、'.join(dates_seen[:4])}")
    if ids_seen:
        header_parts.append(f"关联编号：{'、'.join(ids_seen[:4])}")
    if risks_seen:
        header_parts.append(f"命中风险词：{'、'.join(risks_seen[:4])}")
    if conflict_alerts:
        header_parts.extend(conflict_alerts)

    answer = "；".join(header_parts) + "。\n\n" + "\n".join(summary_lines)
    return AskEvidenceResponse(
        question=payload.question,
        answer=answer,
        answer_mode="extractive_summary",
        key_dates=dates_seen[:6],
        key_identifiers=ids_seen[:6],
        risk_signals=risks_seen[:6],
        conflict_alerts=conflict_alerts,
        warnings=warnings,
        retrieval_status=search_resp.retrieval_status,
        citations=citations,
    )
