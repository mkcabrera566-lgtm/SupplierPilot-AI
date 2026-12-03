"""Deterministic Chinese + English tokenizer & audit identifier extractor (ADR-003, ADR-006)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

TOKENIZER_VERSION = "v1"

# CJK Unified Ideographs range
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
# Alphanumeric + meaningful compound separators (-, /, :, .)
_LATIN_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-/:.][a-z0-9]+)*", re.IGNORECASE)

# Audit domain exact identifier extractors
_ISO_STANDARD_RE = re.compile(
    r"\b(?:ISO(?:/IEC)?|IATF|IEC|GB/T|ASTM|EN|ANSI|RoHS|REACH)\s*[-:]?\s*\d{3,6}(?:[-:]\d{2,4})?\b",
    re.IGNORECASE,
)
_CERT_NO_RE = re.compile(
    r"\b(?:CERT|CN|US|EU|QA|QC|SOP|DOC|AUD|SUP)[-_][A-Z0-9]{2,8}(?:[-_][A-Z0-9]{2,10})*\b",
    re.IGNORECASE,
)
_LOT_NO_RE = re.compile(
    r"\b(?:LOT|BATCH|SN|PO)[-_#: ]?[A-Z0-9]{3,16}(?:[-_][A-Z0-9]{1,8})*\b",
    re.IGNORECASE,
)
_USCC_TAX_ID_RE = re.compile(r"\b[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}\b")
_ISO_DATE_RE = re.compile(r"\b(20\d{2}|19\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])\b")
_CN_DATE_RE = re.compile(r"(20\d{2}|19\d{2})年(0?[1-9]|1[0-2])月(0?[1-9]|[12]\d|3[01])日")


@dataclass(frozen=True)
class ExtractedIdentifier:
    id_type: str
    raw_value: str
    normalized_value: str


def normalize_identifier(raw: str) -> str:
    """Normalize identifier while preserving meaningful `-`, `/`, `:` separators (ADR-003)."""
    text = unicodedata.normalize("NFKC", raw).strip().upper()
    text = re.sub(r"\s*([-/:])\s*", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return text


def tokenize_bilingual(text: str) -> list[str]:
    """Produce deterministic space-separated Chinese + English tokens for PG `simple` tsvector.

    Emits:
    - Lowercased English/numeric tokens AND their sub-parts when separated by `-` / `/` / `:`.
    - CJK bigrams (plus unigrams for 1-char runs and boundaries) so Chinese audit phrases
      match accurately in PG `to_tsvector('simple', search_tokens)` without custom C plugins.
    """
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", text).lower()
    tokens: list[str] = []

    for match in _LATIN_TOKEN_RE.finditer(norm):
        tok = match.group(0)
        tokens.append(tok)
        if any(sep in tok for sep in ("-", "/", ":", ".")):
            for part in re.split(r"[-/:.]+", tok):
                if part and part != tok:
                    tokens.append(part)

    for match in _CJK_RE.finditer(norm):
        run = match.group(0)
        n = len(run)
        if n == 1:
            tokens.append(run)
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])
            tokens.extend(run)
    return tokens


def build_search_tokens(text: str) -> str:
    """Build deterministic space-joined token string stored in `document_chunks.search_tokens`."""
    # Preserve order while deduplicating excessive repeats to keep tsvector compact
    seen: dict[str, int] = {}
    out: list[str] = []
    for tok in tokenize_bilingual(text):
        cnt = seen.get(tok, 0)
        if cnt < 4:
            seen[tok] = cnt + 1
            out.append(tok)
    return " ".join(out)


def build_tsquery_expression(query: str) -> str:
    """Build safe PostgreSQL `simple` tsquery expression from user query (no syntax errors)."""
    raw_tokens = tokenize_bilingual(query)
    if not raw_tokens:
        return ""
    # Prefer bigrams & multi-char tokens; keep unigrams only if nothing longer exists
    strong = [t for t in dict.fromkeys(raw_tokens) if len(t) >= 2]
    chosen = strong[:16] if strong else list(dict.fromkeys(raw_tokens))[:16]
    escaped = [re.sub(r"[^a-z0-9\u4e00-\u9fff_\-/:.]", "", t) for t in chosen]
    escaped = [t for t in escaped if t]
    if not escaped:
        return ""
    # Use OR (`|`) across query tokens so ts_rank_cd naturally scores full-match highest while recalling partial matches
    return " | ".join(f"'{t}'" for t in escaped)


def extract_identifiers(text: str) -> list[ExtractedIdentifier]:
    """Extract normalized audit identifiers (ISO standards, cert numbers, tax IDs, dates, lot numbers)."""
    if not text:
        return []
    norm_text = unicodedata.normalize("NFKC", text)
    found: dict[tuple[str, str], ExtractedIdentifier] = {}

    for pattern, id_type in (
        (_ISO_STANDARD_RE, "iso_standard"),
        (_CERT_NO_RE, "cert_no"),
        (_LOT_NO_RE, "lot_no"),
        (_USCC_TAX_ID_RE, "tax_id"),
    ):
        for m in pattern.finditer(norm_text):
            raw = m.group(0).strip()
            norm = normalize_identifier(raw)
            if len(norm) >= 4:
                found[(id_type, norm)] = ExtractedIdentifier(id_type, raw, norm)

    for m in _ISO_DATE_RE.finditer(norm_text):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        norm = f"{y:04d}-{mo:02d}-{d:02d}"
        found[("date", norm)] = ExtractedIdentifier("date", m.group(0), norm)

    for m in _CN_DATE_RE.finditer(norm_text):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        norm = f"{y:04d}-{mo:02d}-{d:02d}"
        found[("date", norm)] = ExtractedIdentifier("date", m.group(0), norm)

    return list(found.values())
