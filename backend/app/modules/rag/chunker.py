"""Structure-aware chunker producing immutable document_chunks and document_identifiers (ADR-006)."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from app.core.ids import new_uuid7
from app.modules.rag.tokenizer import (
    TOKENIZER_VERSION,
    ExtractedIdentifier,
    build_search_tokens,
    extract_identifiers,
)

MAX_CHUNK_CHARS = 1200
CHUNK_OVERLAP_CHARS = 150


@dataclass(frozen=True)
class PreparedChunk:
    id: UUID
    ordinal: int
    node_type: str
    content: str
    parent_chunk_id: UUID | None
    provenance: dict
    search_tokens: str
    tokenizer_version: str
    ocr_confidence: float | None
    identifiers: list[ExtractedIdentifier] = field(default_factory=list)


def _split_long_text(text: str, max_chars: int = MAX_CHUNK_CHARS, overlap: int = CHUNK_OVERLAP_CHARS) -> list[str]:
    clean = text.strip()
    if len(clean) <= max_chars:
        return [clean] if clean else []

    segments: list[str] = []
    start = 0
    n = len(clean)
    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            # Prefer breaking on newline or sentence boundary
            cut = max(clean.rfind("\n", start + max_chars // 2, end), clean.rfind("。", start + max_chars // 2, end), clean.rfind(". ", start + max_chars // 2, end))
            if cut > start:
                end = cut + 1
        piece = clean[start:end].strip()
        if piece:
            segments.append(piece)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return segments


def build_chunks_from_blocks(blocks: list[dict]) -> list[PreparedChunk]:
    """Convert ParsedDocument block dicts into structure-aware chunks with parent-child links."""
    prepared: list[PreparedChunk] = []
    block_id_to_chunk_id: dict[str, UUID] = {}
    ordinal = 0

    for blk in blocks:
        content = str(blk.get("content") or "").strip()
        if not content:
            continue
        node_type = str(blk.get("node_type") or "paragraph")
        block_id = str(blk.get("block_id") or f"blk-{ordinal}")
        parent_block_id = blk.get("parent_block_id")
        parent_chunk_id = block_id_to_chunk_id.get(str(parent_block_id)) if parent_block_id else None
        base_prov = dict(blk.get("provenance") or {})
        ocr_conf = blk.get("ocr_confidence")

        pieces = _split_long_text(content)
        if len(pieces) == 1:
            cid = new_uuid7()
            block_id_to_chunk_id[block_id] = cid
            prepared.append(
                PreparedChunk(
                    id=cid,
                    ordinal=ordinal,
                    node_type=node_type,
                    content=pieces[0],
                    parent_chunk_id=parent_chunk_id,
                    provenance=base_prov,
                    search_tokens=build_search_tokens(pieces[0]),
                    tokenizer_version=TOKENIZER_VERSION,
                    ocr_confidence=float(ocr_conf) if ocr_conf is not None else None,
                    identifiers=extract_identifiers(pieces[0]),
                )
            )
            ordinal += 1
        else:
            # Create a parent container chunk + child slices so parent expansion preserves full context
            parent_cid = new_uuid7()
            block_id_to_chunk_id[block_id] = parent_cid
            prepared.append(
                PreparedChunk(
                    id=parent_cid,
                    ordinal=ordinal,
                    node_type=node_type,
                    content=content[:4000],
                    parent_chunk_id=parent_chunk_id,
                    provenance={**base_prov, "chunk_role": "parent"},
                    search_tokens=build_search_tokens(content[:4000]),
                    tokenizer_version=TOKENIZER_VERSION,
                    ocr_confidence=float(ocr_conf) if ocr_conf is not None else None,
                    identifiers=extract_identifiers(content[:4000]),
                )
            )
            ordinal += 1
            for s_idx, piece in enumerate(pieces):
                child_cid = new_uuid7()
                # Text-sliced child shares parent region rather than exact sub-slice bbox:
                # mark precise_locatable=False unless exact slice bounds are known (ADR-005/006).
                child_prov = {
                    **base_prov,
                    "chunk_role": "child",
                    "slice_index": s_idx,
                    "precise_locatable": False,
                }
                prepared.append(
                    PreparedChunk(
                        id=child_cid,
                        ordinal=ordinal,
                        node_type=node_type,
                        content=piece,
                        parent_chunk_id=parent_cid,
                        provenance=child_prov,
                        search_tokens=build_search_tokens(piece),
                        tokenizer_version=TOKENIZER_VERSION,
                        ocr_confidence=float(ocr_conf) if ocr_conf is not None else None,
                        identifiers=extract_identifiers(piece),
                    )
                )
                ordinal += 1

    return prepared
