"""Deterministic context-aware evidence fact extractor (dates, roles, negation-safe risk signals).

Pure Python utility in ``app.core`` (zero imports from ``app.modules`` or ``app.adapters``)
shared by RAG evidence summary and evaluation checks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_DATE_RE = re.compile(r"(19|20)\d{2}[-/.年](1[0-2]|0?[1-9])[-/.月](3[01]|[12]\d|0?[1-9])日?")
_ID_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ISO|IATF|CERT|NO|GB/T|GB|IEC|HT|BID|EHS|CONTRACT)[-\s]?[A-Z0-9][\w.:/-]{2,20}(?![A-Za-z0-9])",
    re.IGNORECASE,
)

_EXPIRY_HINTS = (
    "有效期至",
    "有效期到",
    "到期日",
    "到期时间",
    "截止日期",
    "截止至",
    "失效日",
    "valid until",
    "valid through",
    "valid to",
    "expires",
    "expiry",
    "expiration",
)
_ISSUED_HINTS = (
    "签发日",
    "签发日期",
    "发证日",
    "发证日期",
    "颁发日",
    "颁发日期",
    "出具日",
    "issued",
    "issue date",
)
_EFFECTIVE_HINTS = (
    "生效日",
    "生效日期",
    "起算日",
    "开始日期",
    "effective from",
    "effective date",
    "valid from",
)

# Positive/negated phrases that neutralize a risk token immediately following them
_NEGATED_RISK_PATTERNS = (
    "未过期",
    "未失效",
    "未超标",
    "无违约",
    "未发现违约",
    "未发现超标",
    "不存在不符合",
    "无不符合",
    "未受处罚",
    "无处罚",
    "未发生冲突",
    "无冲突",
    "not expired",
    "not revoked",
    "no violation",
    "no non-compliance",
    "within limit",
    "no conflict",
)

_RISK_TERMS = (
    "过期",
    "失效",
    "处罚",
    "违约",
    "超标",
    "不符合",
    "负偏离",
    "废标",
    "吊销",
    "expired",
    "revoked",
    "non-compliant",
    "violation",
    "exceeded limit",
)


@dataclass(frozen=True)
class ExtractedDateFact:
    raw: str
    normalized: str
    role: str  # expiry_date | issued_date | effective_date | other_date


def _normalize_date(raw: str) -> str:
    m = re.match(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", raw)
    if not m:
        return raw
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def extract_date_facts(text: str) -> list[ExtractedDateFact]:
    """Extract dates with semantic role classified from the closest preceding clause context."""
    facts: list[ExtractedDateFact] = []
    seen: set[tuple[str, str]] = set()
    role_hints = (
        ("expiry_date", _EXPIRY_HINTS),
        ("issued_date", _ISSUED_HINTS),
        ("effective_date", _EFFECTIVE_HINTS),
    )
    for m in _DATE_RE.finditer(text):
        raw = m.group(0)
        norm = _normalize_date(raw)
        # Restrict primarily to the preceding text within the current clause
        pre_raw = text[max(0, m.start() - 32) : m.start()]
        clause_pre = re.split(r"[，,。；;\n]", pre_raw)[-1].lower()

        best_role = "other_date"
        best_pos = -1
        for role_name, hints in role_hints:
            for h in hints:
                pos = clause_pre.rfind(h)
                if pos > best_pos:
                    best_pos = pos
                    best_role = role_name

        # Fallback: check immediately following short suffix in the same clause (e.g. "2027-12-31 到期")
        if best_role == "other_date":
            post_raw = text[m.end() : min(len(text), m.end() + 12)]
            clause_post = re.split(r"[，,。；;\n]", post_raw)[0].lower()
            for role_name, hints in role_hints:
                if any(h in clause_post for h in hints):
                    best_role = role_name
                    break

        key = (norm, best_role)
        if key not in seen:
            seen.add(key)
            facts.append(ExtractedDateFact(raw=raw, normalized=norm, role=best_role))
    return facts


def extract_identifiers(text: str) -> list[str]:
    out: list[str] = []
    for m in _ID_RE.finditer(text):
        norm = re.sub(r"\s+", "-", m.group(0).strip().upper())
        if norm not in out:
            out.append(norm)
    return out


def extract_risk_signals(text: str) -> list[str]:
    """Detect risk signals while respecting negation prefixes such as '未过期' / '未超标'."""
    masked = text.lower()
    for phrase in _NEGATED_RISK_PATTERNS:
        masked = masked.replace(phrase, " ")

    found: list[str] = []
    for term in _RISK_TERMS:
        if term in masked and term not in found:
            found.append(term)
    return found


def detect_date_role_conflicts(date_facts: list[ExtractedDateFact]) -> list[str]:
    """Flag conflicts ONLY when the same semantic date role (e.g. expiry_date) has conflicting dates."""
    by_role: dict[str, set[str]] = {}
    for fact in date_facts:
        if fact.role in ("expiry_date", "issued_date", "effective_date"):
            by_role.setdefault(fact.role, set()).add(fact.normalized)

    role_labels = {
        "expiry_date": "到期/有效期日",
        "issued_date": "签发日期",
        "effective_date": "生效日期",
    }
    alerts: list[str] = []
    for role, dates in by_role.items():
        if len(dates) >= 2:
            label = role_labels.get(role, role)
            alerts.append(f"检测到同一字段「{label}」存在多个不同日期（{' / '.join(sorted(dates))}），请人工核对是否跨文档冲突")
    return alerts
