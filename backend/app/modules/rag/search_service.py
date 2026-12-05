"""Project-authorized 3-track hybrid search with exact cosine fallback & RRF (ADR-003, ADR-006)."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text

from app.core.db.tenant import tenant_transaction
from app.modules.rag.ports.embedding import EmbeddingPort, RerankCandidate, RerankerPort
from app.modules.rag.schemas import (
    ChunkDetailResponse,
    HybridSearchRequest,
    HybridSearchResponse,
    SearchHitItem,
)
from app.modules.rag.tokenizer import (
    build_tsquery_expression,
    extract_identifiers,
    normalize_identifier,
)

_TENANT_WIDE_PROJECT_ROLES = frozenset({"tenant_admin", "audit_manager"})
EXACT_COSINE_CHUNK_THRESHOLD = 2000
RRF_K = 60
PER_TRACK_LIMIT = 30
MAX_HITS_PER_DOC_VERSION = 4
SEARCH_CONFIG_VERSION = "rag-rrf-v1"


def format_pgvector(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


async def verify_project_read_access(
    session,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> None:
    """ADR-006 iron law: validate caller's authorization on project_id BEFORE any chunk/document query."""
    exists = await session.scalar(
        text(
            """
            SELECT 1 FROM audit_projects
            WHERE tenant_id = :tid AND id = :pid AND deleted_at IS NULL
            """
        ),
        {"tid": tenant_id, "pid": project_id},
    )
    if not exists:
        raise HTTPException(status_code=404, detail="Audit project not found")

    if actor_role in _TENANT_WIDE_PROJECT_ROLES:
        return

    member = await session.scalar(
        text(
            """
            SELECT 1 FROM project_memberships
            WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid
            """
        ),
        {"tid": tenant_id, "pid": project_id, "uid": actor_user_id},
    )
    if not member:
        raise HTTPException(status_code=403, detail="No authorization to access this audit project")


async def _resolve_embedding_space(session, *, requested_space_id: UUID | None) -> dict | None:
    if requested_space_id is not None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id, provider_key, model_key, model_revision, dimensions, metric, normalized
                    FROM embedding_spaces
                    WHERE id = :sid
                    """
                ),
                {"sid": requested_space_id},
            )
        ).mappings().one_or_none()
        return dict(row) if row else None

    row = (
        await session.execute(
            text(
                """
                SELECT id, provider_key, model_key, model_revision, dimensions, metric, normalized
                FROM embedding_spaces
                WHERE is_active = true
                ORDER BY created_at ASC
                LIMIT 1
                """
            )
        )
    ).mappings().one_or_none()
    return dict(row) if row else None


@dataclass
class _FusionEntry:
    chunk_id: UUID
    rrf_score: float = 0.0
    matched_tracks: set[str] = field(default_factory=set)
    identifier_matches: list[str] = field(default_factory=list)
    lexical_score: float | None = None
    vector_similarity: float | None = None


async def hybrid_search_project(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: HybridSearchRequest,
    embedding_port: EmbeddingPort | None = None,
    reranker_port: RerankerPort | None = None,
    exact_threshold: int = EXACT_COSINE_CHUNK_THRESHOLD,
    frozen_manifest_docs: list[dict] | None = None,
) -> HybridSearchResponse:
    """Execute project-scoped 3-track hybrid search (Exact ID + Unified Lexical + Isolated Vector).

    When `frozen_manifest_docs` is supplied (from an audit run's frozen manifest), retrieval strictly
    intersects currently authorized active project documents WITH the exact frozen
    `(version_id, parse_id, content_sha256)` tuples (Finding #8).
    """
    warnings: list[str] = []
    retrieval_status = "complete"
    search_strategy = "lexical_only"
    reranker_status = "disabled"

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        # 1. Mandatory caller -> project authorization BEFORE touching any document/chunk data
        await verify_project_read_access(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )

        # Resolve authorized parse scope. When `frozen_manifest_docs` is supplied, pin exact
        # (version_id, parse_id, sha256_hex) tuples intersected with current active authorization.
        filter_vids = list(payload.document_version_ids) if payload.document_version_ids else None
        frozen_vids: list[UUID] | None = None
        frozen_pids: list[UUID] | None = None
        frozen_sha_by_vid: dict[UUID, str] = {}

        if frozen_manifest_docs is not None:
            frozen_vids = []
            frozen_pids = []
            missing_parse_or_hash = 0
            for fd in frozen_manifest_docs:
                raw_vid = fd.get("version_id")
                raw_pid = fd.get("parse_id")
                raw_sha = str(fd.get("sha256_hex") or "").strip().lower()
                if not raw_vid or not raw_sha:
                    missing_parse_or_hash += 1
                    continue
                vid_u = UUID(str(raw_vid))
                frozen_sha_by_vid[vid_u] = raw_sha
                if not raw_pid or fd.get("parse_status") not in ("complete", "partial"):
                    missing_parse_or_hash += 1
                    continue
                frozen_vids.append(vid_u)
                frozen_pids.append(UUID(str(raw_pid)))
                if fd.get("parse_status") == "partial":
                    retrieval_status = "degraded"
                    warnings.append(f"Frozen document version {vid_u} has partial parse status.")

            if missing_parse_or_hash > 0:
                if not frozen_vids:
                    retrieval_status = "failed"
                else:
                    retrieval_status = "degraded"
                warnings.append(
                    f"Frozen manifest contains {missing_parse_or_hash} document(s) without complete parse/hash."
                )

            if not frozen_vids:
                return HybridSearchResponse(
                    project_id=project_id,
                    query=payload.query,
                    retrieval_status=retrieval_status,  # type: ignore[arg-type]
                    search_strategy="exact_cosine",
                    reranker_status="disabled",
                    authorized_chunk_count=0,
                    space_id=payload.space_id or (embedding_port.space_id if embedding_port else None),
                    config_version=SEARCH_CONFIG_VERSION,
                    warnings=warnings,
                    hits=[],
                )

            # Verify live authorization & exact content_sha256 match for EVERY frozen tuple
            live_rows = (
                await session.execute(
                    text(
                        """
                        SELECT pdv.document_version_id, dv.content_sha256, dp.id AS parse_id, dp.parse_status
                        FROM project_document_versions pdv
                        JOIN document_versions dv
                          ON dv.tenant_id = pdv.tenant_id AND dv.id = pdv.document_version_id
                        JOIN documents d
                          ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                        JOIN document_parses dp
                          ON dp.tenant_id = dv.tenant_id
                         AND dp.document_version_id = dv.id
                         AND dp.id = ANY(CAST(:frozen_pids AS uuid[]))
                        WHERE pdv.tenant_id = :tid
                          AND pdv.project_id = :pid
                          AND pdv.status = 'active'
                          AND dv.upload_status = 'ready'
                          AND d.deleted_at IS NULL
                          AND pdv.document_version_id = ANY(CAST(:frozen_vids AS uuid[]))
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "pid": project_id,
                        "frozen_vids": frozen_vids,
                        "frozen_pids": frozen_pids,
                    },
                )
            ).mappings().all()

            verified_vids: list[UUID] = []
            verified_pids: list[UUID] = []
            expected_pairs = set(zip(frozen_vids, frozen_pids, strict=True))
            for lr in live_rows:
                vid_u = lr["document_version_id"]
                pid_u = lr["parse_id"]
                live_sha = bytes(lr["content_sha256"]).hex().lower()
                if (vid_u, pid_u) in expected_pairs and frozen_sha_by_vid.get(vid_u) == live_sha:
                    verified_vids.append(vid_u)
                    verified_pids.append(pid_u)

            if len(verified_vids) < len(frozen_vids):
                warnings.append(
                    f"Frozen manifest authorization/hash drift: {len(frozen_vids) - len(verified_vids)} document(s) revoked or hash-mismatched."
                )
                retrieval_status = "failed" if not verified_vids else "degraded"

            if not verified_vids:
                return HybridSearchResponse(
                    project_id=project_id,
                    query=payload.query,
                    retrieval_status=retrieval_status,  # type: ignore[arg-type]
                    search_strategy="exact_cosine",
                    reranker_status="disabled",
                    authorized_chunk_count=0,
                    space_id=payload.space_id or (embedding_port.space_id if embedding_port else None),
                    config_version=SEARCH_CONFIG_VERSION,
                    warnings=warnings,
                    hits=[],
                )

            scope_cte = """
                WITH latest_parses AS (
                    SELECT dp.document_version_id, dp.id AS parse_id
                    FROM document_parses dp
                    JOIN project_document_versions pdv
                      ON pdv.tenant_id = dp.tenant_id
                     AND pdv.document_version_id = dp.document_version_id
                    JOIN document_versions dv
                      ON dv.tenant_id = dp.tenant_id
                     AND dv.id = dp.document_version_id
                    JOIN documents d
                      ON d.tenant_id = dv.tenant_id
                     AND d.id = dv.document_id
                    WHERE dp.tenant_id = :tid
                      AND pdv.project_id = :pid
                      AND pdv.status = 'active'
                      AND dv.upload_status = 'ready'
                      AND d.deleted_at IS NULL
                      AND dp.parse_status IN ('complete', 'partial')
                      AND dp.document_version_id = ANY(CAST(:verified_vids AS uuid[]))
                      AND dp.id = ANY(CAST(:verified_pids AS uuid[]))
                )
            """
            base_params = {
                "tid": tenant_id,
                "pid": project_id,
                "verified_vids": verified_vids,
                "verified_pids": verified_pids,
            }
        else:
            # ADR-006 coverage audit: inspect ALL active attached document versions to distinguish
            # ingestion gaps (pending/partial/failed parses) from genuinely absent evidence!
            coverage_rows = (
                await session.execute(
                    text(
                        """
                        SELECT pdv.document_version_id,
                               latest.parse_status
                        FROM project_document_versions pdv
                        JOIN document_versions dv
                          ON dv.tenant_id = pdv.tenant_id AND dv.id = pdv.document_version_id
                        JOIN documents d
                          ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                        LEFT JOIN LATERAL (
                            SELECT dp.parse_status
                            FROM document_parses dp
                            WHERE dp.tenant_id = pdv.tenant_id
                              AND dp.document_version_id = pdv.document_version_id
                            ORDER BY dp.created_at DESC
                            LIMIT 1
                        ) latest ON true
                        WHERE pdv.tenant_id = :tid
                          AND pdv.project_id = :pid
                          AND pdv.status = 'active'
                          AND dv.upload_status = 'ready'
                          AND d.deleted_at IS NULL
                          AND (CAST(:filter_vids AS uuid[]) IS NULL OR pdv.document_version_id = ANY(CAST(:filter_vids AS uuid[])))
                        """
                    ),
                    {"tid": tenant_id, "pid": project_id, "filter_vids": filter_vids},
                )
            ).mappings().all()

            total_attached = len(coverage_rows)
            failed_docs = sum(1 for r in coverage_rows if r["parse_status"] == "failed")
            partial_docs = sum(1 for r in coverage_rows if r["parse_status"] == "partial")
            pending_docs = sum(1 for r in coverage_rows if r["parse_status"] in (None, "pending", "running"))
            if total_attached > 0 and failed_docs == total_attached:
                retrieval_status = "failed"
                warnings.append(f"Ingestion failed for all {failed_docs} attached document version(s).")
            elif failed_docs > 0 or partial_docs > 0 or pending_docs > 0:
                retrieval_status = "degraded"
                warnings.append(
                    f"Ingestion coverage incomplete: {pending_docs} pending, {partial_docs} partial, {failed_docs} failed."
                )

            scope_cte = """
                WITH latest_parses AS (
                    SELECT DISTINCT ON (dp.document_version_id)
                        dp.document_version_id, dp.id AS parse_id
                    FROM document_parses dp
                    JOIN project_document_versions pdv
                      ON pdv.tenant_id = dp.tenant_id
                     AND pdv.document_version_id = dp.document_version_id
                    JOIN document_versions dv
                      ON dv.tenant_id = dp.tenant_id
                     AND dv.id = dp.document_version_id
                    JOIN documents d
                      ON d.tenant_id = dv.tenant_id
                     AND d.id = dv.document_id
                    WHERE dp.tenant_id = :tid
                      AND pdv.project_id = :pid
                      AND pdv.status = 'active'
                      AND dv.upload_status = 'ready'
                      AND d.deleted_at IS NULL
                      AND dp.parse_status IN ('complete', 'partial')
                      AND (CAST(:filter_vids AS uuid[]) IS NULL OR dp.document_version_id = ANY(CAST(:filter_vids AS uuid[])))
                    ORDER BY dp.document_version_id, dp.created_at DESC
                )
            """
            base_params = {"tid": tenant_id, "pid": project_id, "filter_vids": filter_vids}

        authorized_count = int(
            await session.scalar(
                text(
                    scope_cte
                    + """
                    SELECT COUNT(*)
                    FROM document_chunks dc
                    JOIN latest_parses lp
                      ON lp.document_version_id = dc.document_version_id
                     AND lp.parse_id = dc.parse_id
                    WHERE dc.tenant_id = :tid
                    """
                ),
                base_params,
            )
            or 0
        )

        if authorized_count == 0:
            return HybridSearchResponse(
                project_id=project_id,
                query=payload.query,
                retrieval_status=retrieval_status,  # type: ignore[arg-type]
                search_strategy="exact_cosine",
                reranker_status="disabled",
                authorized_chunk_count=0,
                space_id=payload.space_id or (embedding_port.space_id if embedding_port else None),
                config_version=SEARCH_CONFIG_VERSION,
                warnings=warnings,
                hits=[],
            )

        fusion: dict[UUID, _FusionEntry] = {}

        def _entry(cid: UUID) -> _FusionEntry:
            if cid not in fusion:
                fusion[cid] = _FusionEntry(chunk_id=cid)
            return fusion[cid]

        # 2. Track 1 — Exact Identifier B-tree lookup (ISO standard, cert_no, tax_id, date, lot_no)
        query_ids = extract_identifiers(payload.query)
        norm_values = list({item.normalized_value for item in query_ids})
        # Also allow direct normalized query token if user typed a bare certificate number
        raw_norm = normalize_identifier(payload.query)
        if 4 <= len(raw_norm) <= 64 and " " not in raw_norm:
            norm_values.append(raw_norm)
            norm_values = list(dict.fromkeys(norm_values))

        if norm_values:
            id_rows = (
                await session.execute(
                    text(
                        scope_cte
                        + """
                        SELECT di.chunk_id,
                               array_agg(DISTINCT di.normalized_value) AS matched_vals,
                               COUNT(*) AS match_count
                        FROM document_identifiers di
                        JOIN document_chunks dc
                          ON dc.tenant_id = di.tenant_id AND dc.id = di.chunk_id
                        JOIN latest_parses lp
                          ON lp.document_version_id = dc.document_version_id
                         AND lp.parse_id = dc.parse_id
                        WHERE di.tenant_id = :tid
                          AND di.normalized_value = ANY(CAST(:norm_vals AS text[]))
                        GROUP BY di.chunk_id
                        ORDER BY match_count DESC
                        LIMIT :lim
                        """
                    ),
                    {**base_params, "norm_vals": norm_values, "lim": PER_TRACK_LIMIT},
                )
            ).mappings().all()
            for rank, row in enumerate(id_rows, start=1):
                ent = _entry(row["chunk_id"])
                ent.matched_tracks.add("exact_identifier")
                ent.identifier_matches = list(row["matched_vals"] or [])
                # Exact identifier hits get full RRF weight (boosted slightly above fuzzy matches)
                ent.rrf_score += 1.25 / (RRF_K + rank)

        # 3. Track 2 — Unified Lexical Track (FTS simple tsvector UNION pg_trgm fallback, deduplicated)
        tsq = build_tsquery_expression(payload.query)
        lex_rows = (
            await session.execute(
                text(
                    scope_cte
                    + """
                    SELECT dc.id AS chunk_id,
                           GREATEST(
                               CASE WHEN :tsq <> '' AND dc.search_tsv @@ to_tsquery('simple', :tsq)
                                    THEN ts_rank_cd(dc.search_tsv, to_tsquery('simple', :tsq))
                                    ELSE 0.0 END,
                               similarity(dc.content, :raw_q) * 0.5
                           ) AS lex_score
                    FROM document_chunks dc
                    JOIN latest_parses lp
                      ON lp.document_version_id = dc.document_version_id
                     AND lp.parse_id = dc.parse_id
                    WHERE dc.tenant_id = :tid
                      AND (
                          (:tsq <> '' AND dc.search_tsv @@ to_tsquery('simple', :tsq))
                          OR similarity(dc.content, :raw_q) >= 0.12
                      )
                    ORDER BY lex_score DESC
                    LIMIT :lim
                    """
                ),
                {**base_params, "tsq": tsq, "raw_q": payload.query, "lim": PER_TRACK_LIMIT},
            )
        ).mappings().all()
        for rank, row in enumerate(lex_rows, start=1):
            ent = _entry(row["chunk_id"])
            ent.matched_tracks.add("lexical")
            ent.lexical_score = round(float(row["lex_score"]), 5)
            ent.rrf_score += 1.0 / (RRF_K + rank)

        # 4. Track 3 — Isolated Embedding Space Vector Search (Exact Cosine <= threshold, HNSW iterative > threshold)
        space_row = await _resolve_embedding_space(
            session,
            requested_space_id=payload.space_id or (embedding_port.space_id if embedding_port else None),
        )
        resolved_space_id = space_row["id"] if space_row else None

        if embedding_port is not None and space_row is not None:
            dims = int(space_row["dimensions"])
            if (
                UUID(str(space_row["id"])) != embedding_port.space_id
                or not (1 <= dims <= 2000)
                or embedding_port.dimensions != dims
            ):
                warnings.append(
                    f"Embedding adapter space ({embedding_port.space_id}, {embedding_port.dimensions}d) "
                    f"does not match requested space ({space_row['id']}, {dims}d); vector track skipped."
                )
                if retrieval_status == "complete":
                    retrieval_status = "degraded"
            else:
                qvec_list = embedding_port.embed_query(payload.query)
                if len(qvec_list) != dims:
                    warnings.append("Query embedding dimension mismatch; vector track skipped.")
                    retrieval_status = "degraded"
                else:
                    qvec_str = format_pgvector(qvec_list)
                    space_uuid_str = str(UUID(str(space_row["id"])))

                    if authorized_count <= exact_threshold:
                        search_strategy = "exact_cosine"
                        vec_rows = (
                            await session.execute(
                                text(
                                    scope_cte
                                    + f"""
                                    SELECT ce.chunk_id,
                                           1.0 - ((ce.embedding::vector({dims})) <=> CAST(:qvec AS vector({dims}))) AS sim
                                    FROM chunk_embeddings ce
                                    JOIN document_chunks dc
                                      ON dc.tenant_id = ce.tenant_id AND dc.id = ce.chunk_id
                                    JOIN latest_parses lp
                                      ON lp.document_version_id = dc.document_version_id
                                     AND lp.parse_id = dc.parse_id
                                    WHERE ce.tenant_id = :tid
                                      AND ce.space_id = '{space_uuid_str}'::uuid
                                    ORDER BY (ce.embedding::vector({dims})) <=> CAST(:qvec AS vector({dims})) ASC
                                    LIMIT :lim
                                    """
                                ),
                                {**base_params, "qvec": qvec_str, "lim": PER_TRACK_LIMIT},
                            )
                        ).mappings().all()
                    else:
                        search_strategy = "hnsw_iterative"
                        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
                        vec_rows = (
                            await session.execute(
                                text(
                                    scope_cte
                                    + f"""
                                    SELECT ce.chunk_id,
                                           1.0 - ((ce.embedding::vector({dims})) <=> CAST(:qvec AS vector({dims}))) AS sim
                                    FROM chunk_embeddings ce
                                    JOIN document_chunks dc
                                      ON dc.tenant_id = ce.tenant_id AND dc.id = ce.chunk_id
                                    JOIN latest_parses lp
                                      ON lp.document_version_id = dc.document_version_id
                                     AND lp.parse_id = dc.parse_id
                                    WHERE ce.tenant_id = :tid
                                      AND ce.space_id = '{space_uuid_str}'::uuid
                                    ORDER BY (ce.embedding::vector({dims})) <=> CAST(:qvec AS vector({dims})) ASC
                                    LIMIT :lim
                                    """
                                ),
                                {**base_params, "qvec": qvec_str, "lim": PER_TRACK_LIMIT},
                            )
                        ).mappings().all()
                        if len(vec_rows) < min(payload.top_k, authorized_count):
                            warnings.append("HNSW iterative scan returned fewer candidates than top_k")
                            retrieval_status = "degraded"

                    for rank, row in enumerate(vec_rows, start=1):
                        sim = float(row["sim"])
                        if sim < 0.20:
                            continue
                        ent = _entry(row["chunk_id"])
                        ent.matched_tracks.add("vector")
                        ent.vector_similarity = round(sim, 5)
                        ent.rrf_score += 1.0 / (RRF_K + rank)

        # 5. Rank fused candidates, hydrate authorized chunk metadata + authorized parent context
        ranked_entries = sorted(fusion.values(), key=lambda e: e.rrf_score, reverse=True)
        candidate_ids = [e.chunk_id for e in ranked_entries[: max(payload.top_k * 3, 30)]]
        if not candidate_ids:
            return HybridSearchResponse(
                project_id=project_id,
                query=payload.query,
                retrieval_status=retrieval_status,  # type: ignore[arg-type]
                search_strategy=search_strategy,  # type: ignore[arg-type]
                reranker_status=reranker_status,  # type: ignore[arg-type]
                authorized_chunk_count=authorized_count,
                space_id=resolved_space_id,
                config_version=SEARCH_CONFIG_VERSION,
                warnings=warnings,
                hits=[],
            )

        hydrated_rows = (
            await session.execute(
                text(
                    scope_cte
                    + """
                    SELECT dc.id AS chunk_id,
                           dv.document_id,
                           d.title AS document_title,
                           dc.document_version_id,
                           dv.version_number,
                           dv.original_filename,
                           dc.parse_id,
                           dc.ordinal,
                           dc.node_type,
                           dc.content,
                           dc.parent_chunk_id,
                           pdc.content AS parent_content,
                           dc.provenance_json,
                           dc.ocr_confidence
                    FROM document_chunks dc
                    JOIN latest_parses lp
                      ON lp.document_version_id = dc.document_version_id
                     AND lp.parse_id = dc.parse_id
                    JOIN document_versions dv
                      ON dv.tenant_id = dc.tenant_id AND dv.id = dc.document_version_id
                    JOIN documents d
                      ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    LEFT JOIN document_chunks pdc
                      ON pdc.tenant_id = dc.tenant_id
                     AND pdc.id = dc.parent_chunk_id
                     AND pdc.document_version_id = dc.document_version_id
                    WHERE dc.tenant_id = :tid
                      AND dc.id = ANY(CAST(:cids AS uuid[]))
                    """
                ),
                {**base_params, "cids": candidate_ids},
            )
        ).mappings().all()
        by_id = {row["chunk_id"]: dict(row) for row in hydrated_rows}

        # Optional RerankerPort with transparent degradation (ADR-006)
        ordered_ids = [cid for cid in candidate_ids if cid in by_id]
        if payload.enable_reranker and reranker_port is not None and ordered_ids:
            try:
                rerank_input = [
                    RerankCandidate(
                        chunk_id=cid,
                        content=str(by_id[cid]["content"]),
                        initial_score=fusion[cid].rrf_score,
                    )
                    for cid in ordered_ids[:20]
                ]
                reranked = reranker_port.rerank(payload.query, rerank_input, top_k=payload.top_k)
                reranked_ids = [r.chunk_id for r in reranked if r.chunk_id in by_id]
                if reranked_ids:
                    ordered_ids = reranked_ids
                    reranker_status = "applied"
                else:
                    reranker_status = "reranker_skipped"
            except Exception as exc:  # noqa: BLE001
                reranker_status = "reranker_skipped"
                warnings.append(f"Reranker degraded to RRF: {type(exc).__name__}")

        # Apply per-document-version diversity cap & top_k limit
        doc_ver_counts: dict[UUID, int] = {}
        hits: list[SearchHitItem] = []
        for cid in ordered_ids:
            row = by_id[cid]
            dvid = row["document_version_id"]
            cnt = doc_ver_counts.get(dvid, 0)
            if cnt >= MAX_HITS_PER_DOC_VERSION:
                continue
            doc_ver_counts[dvid] = cnt + 1
            ent = fusion[cid]
            tracks = sorted(ent.matched_tracks)
            hits.append(
                SearchHitItem(
                    chunk_id=cid,
                    document_id=row["document_id"],
                    document_title=str(row["document_title"]),
                    document_version_id=dvid,
                    version_number=int(row["version_number"]),
                    original_filename=str(row["original_filename"]),
                    parse_id=row["parse_id"],
                    ordinal=int(row["ordinal"]),
                    node_type=str(row["node_type"]),
                    content=str(row["content"]),
                    parent_chunk_id=row["parent_chunk_id"] if payload.include_parent else None,
                    parent_content=row["parent_content"] if payload.include_parent else None,
                    provenance=dict(row["provenance_json"] or {}),
                    ocr_confidence=float(row["ocr_confidence"]) if row["ocr_confidence"] is not None else None,
                    rrf_score=round(ent.rrf_score, 6),
                    matched_tracks=tracks,  # type: ignore[arg-type]
                    identifier_matches=ent.identifier_matches,
                    lexical_score=ent.lexical_score,
                    vector_similarity=ent.vector_similarity,
                )
            )
            if len(hits) >= payload.top_k:
                break

        return HybridSearchResponse(
            project_id=project_id,
            query=payload.query,
            retrieval_status=retrieval_status,  # type: ignore[arg-type]
            search_strategy=search_strategy,  # type: ignore[arg-type]
            reranker_status=reranker_status,  # type: ignore[arg-type]
            authorized_chunk_count=authorized_count,
            space_id=resolved_space_id,
            config_version=SEARCH_CONFIG_VERSION,
            warnings=warnings,
            hits=hits,
        )


async def get_authorized_chunk_detail(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    chunk_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> ChunkDetailResponse:
    """Authorized chunk & parent detail lookup enforcing both project membership and active link."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        await verify_project_read_access(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )
        row = (
            await session.execute(
                text(
                    """
                    SELECT dc.id AS chunk_id,
                           dv.document_id,
                           d.title AS document_title,
                           dc.document_version_id,
                           dv.version_number,
                           dc.parse_id,
                           dc.ordinal,
                           dc.node_type,
                           dc.content,
                           dc.parent_chunk_id,
                           pdc.content AS parent_content,
                           dc.provenance_json,
                           dc.ocr_confidence
                    FROM document_chunks dc
                    JOIN project_document_versions pdv
                      ON pdv.tenant_id = dc.tenant_id
                     AND pdv.document_version_id = dc.document_version_id
                    JOIN document_versions dv
                      ON dv.tenant_id = dc.tenant_id AND dv.id = dc.document_version_id
                    JOIN documents d
                      ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    LEFT JOIN document_chunks pdc
                      ON pdc.tenant_id = dc.tenant_id
                     AND pdc.id = dc.parent_chunk_id
                     AND pdc.document_version_id = dc.document_version_id
                    WHERE dc.tenant_id = :tid
                      AND dc.id = :cid
                      AND pdv.project_id = :pid
                      AND pdv.status = 'active'
                      AND dv.upload_status = 'ready'
                      AND d.deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "cid": chunk_id, "pid": project_id},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Chunk not found or document revoked from project")

        return ChunkDetailResponse(
            chunk_id=row["chunk_id"],
            document_id=row["document_id"],
            document_title=str(row["document_title"]),
            document_version_id=row["document_version_id"],
            version_number=int(row["version_number"]),
            parse_id=row["parse_id"],
            ordinal=int(row["ordinal"]),
            node_type=str(row["node_type"]),
            content=str(row["content"]),
            parent_chunk_id=row["parent_chunk_id"],
            parent_content=row["parent_content"],
            provenance=dict(row["provenance_json"] or {}),
            ocr_confidence=float(row["ocr_confidence"]) if row["ocr_confidence"] is not None else None,
        )
