"""Conservative, source-located expiry comparison for the ISO QMS playbook."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import date

_CERT_ID = r"[A-Z0-9][A-Z0-9-]{2,63}"
_TEXT_ID = re.compile(
    rf"(?:certificate\s*(?:no\.?|number|#)|证书编号)\s*[:：]?\s*({_CERT_ID})(?![\w./:-])",
    re.IGNORECASE,
)
_DATE = r"[0-9]{4}(?:-[0-9]{1,2}-[0-9]{1,2}|/[0-9]{1,2}/[0-9]{1,2}|年[0-9]{1,2}月[0-9]{1,2}日)"
_TEXT_EXPIRY = re.compile(
    rf"(?:valid\s+until|expir(?:y|ation)\s+date|有效期至|到期日|证照终止时间)\s*[:：]?\s*({_DATE})(?![\d/-])",
    re.IGNORECASE,
)
_CELL = re.compile(r"(?:^| \| )([A-Z]{1,3})([1-9]\d*)=([^\n]*?)(?= \| [A-Z]{1,3}[1-9]\d*=|$)")
_ID_HEADERS = {"certificate no", "certificate number", "证书编号"}
_EXPIRY_HEADERS = {"valid until", "expiry date", "expiration date", "有效期至", "到期日"}


def _valid_id(value: str) -> str | None:
    value = value.upper()
    return value if re.fullmatch(_CERT_ID, value) and any(c.isdigit() for c in value) else None


def _valid_date(value: str) -> str | None:
    if not re.fullmatch(_DATE, value):
        return None
    try:
        return date(*map(int, re.split(r"[-/年月]", value.rstrip("日")))).isoformat()
    except ValueError:
        return None


def warning_messages(values: list) -> list[str]:
    """Read both legacy strings and new structured warnings without changing signed report shape."""
    return [value if isinstance(value, str) else value["message"] for value in values]


def certificate_facts(
    chunks: list[Mapping], documents: Mapping[str, dict]
) -> dict[str, list[dict]]:
    sources: dict[str, dict[tuple[str, str], dict]] = defaultdict(dict)
    sheets: dict[tuple[str, str], dict[int, dict[str, str]]] = defaultdict(dict)

    def record(cid: str, expiry: str, doc_key: str, locator: dict) -> None:
        doc = documents[doc_key]
        sources[cid].setdefault(
            (doc_key, expiry),
            {
                "document_id": doc["document_id"],
                "document_version_id": doc_key,
                "original_filename": doc["original_filename"],
                "expiry_date": expiry,
                **locator,
            },
        )

    for chunk in chunks:
        doc_key = str(chunk["document_version_id"])
        loc = chunk["provenance_json"]
        if doc_key not in documents or not loc or loc.get("chunk_role") == "child":
            continue
        content = chunk["content"]
        kind = loc.get("locator_kind")
        if kind in ("pdf_regions", "docx_structure"):
            if loc.get("chunk_role") == "parent" and len(content) >= 4000:
                continue  # A truncated paragraph can hide a second certificate.
            if kind == "pdf_regions":
                if (
                    loc.get("source_type") != "native_text"
                    or not loc.get("page")
                    or not loc.get("regions")
                ):
                    continue
                locator = {"kind": "pdf", "anchor": loc}
            else:
                if (
                    loc.get("part") != "body"
                    or loc.get("paragraph_index") is None
                    or not loc.get("structure_path")
                ):
                    continue
                locator = {"kind": "docx", "anchor": loc}
            ids = {_valid_id(i) for i in _TEXT_ID.findall(content)}
            raw_dates = _TEXT_EXPIRY.findall(content)
            dates = {_valid_date(d) for d in raw_dates}
            if len(ids) == len(dates) == 1:
                cid = next(iter(ids))
                expiry = next(iter(dates))
                if cid and expiry:
                    record(
                        cid,
                        expiry,
                        doc_key,
                        {**locator, "raw_date": raw_dates[0]},
                    )
        elif loc.get("locator_kind") == "excel_range" and loc.get("sheet_name"):
            sheet = sheets[doc_key, loc["sheet_name"]]
            for line in content.splitlines():
                cells = [(col, int(row), cell.strip()) for col, row, cell in _CELL.findall(line)]
                if cells and len({row for _, row, _ in cells}) == 1:
                    bucket = sheet.setdefault(cells[0][1], {})
                    for col, _, value in cells:
                        bucket.setdefault(col, value)

    for (doc_key, sheet), rows in sheets.items():
        columns: tuple[str, str] | None = None
        for row, cells in sorted(rows.items()):
            names = {col: v.casefold().rstrip(".") for col, v in cells.items()}
            ids = [col for col, v in names.items() if v in _ID_HEADERS]
            expiries = [col for col, v in names.items() if v in _EXPIRY_HEADERS]
            if ids or expiries:
                columns = (ids[0], expiries[0]) if len(ids) == len(expiries) == 1 else None
                continue
            if not columns:
                continue
            id_col, expiry_col = columns
            cid = _valid_id(cells.get(id_col, ""))
            expiry = _valid_date(cells.get(expiry_col, ""))
            if cid and expiry:
                record(
                    cid,
                    expiry,
                    doc_key,
                    {
                        "kind": "spreadsheet",
                        "sheet_name": sheet,
                        "cell": f"{expiry_col}{row}",
                        "raw_date": cells[expiry_col],
                    },
                )

    return {cid: list(items.values()) for cid, items in sources.items()}


def certificate_expiry_conflicts(
    chunks: list[Mapping], documents: Mapping[str, dict]
) -> list[dict]:
    sources = certificate_facts(chunks, documents)
    result = []
    for cid, items in sorted(sources.items()):
        if (
            len({str(item["document_id"]) for item in items}) < 2
            or len({item["expiry_date"] for item in items}) < 2
        ):
            continue
        evidence = sorted(
            items, key=lambda s: (s["kind"], s["original_filename"], s["expiry_date"])
        )
        summary = "；".join(f"{s['original_filename']}={s['expiry_date']}" for s in evidence)
        result.append(
            {
                "certificate_id": cid,
                "message": f"证书 {cid} 到期日冲突：{summary}",
                "evidence": evidence,
            }
        )
    return result
