"""Two-stage streaming Excel (.xlsx) & legacy (.xls) parser (ADR-005).

Stage 1: Parse OOXML workbook relationships + streaming XML `<mergeCells>` with overlap/bounds validation.
Stage 2: Stream values and formulas via `openpyxl(read_only=True)` in dual pass (`data_only=False` + `data_only=True`)
         so every formula cell preserves `formula_expr`, `cached_value`, and explicit `cache_status`
         (`present_unverified` | `missing` | `error`), NEVER coercing a missing cached value to `0` or `""`.
Legacy `.xls`: Isolated `xlrd` adapter explicitly flagging `derived_from_conversion=True`.
"""

from __future__ import annotations

import posixpath
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path

import openpyxl
from openpyxl.utils.cell import (
    column_index_from_string,
    coordinate_from_string,
    get_column_letter,
    range_boundaries,
)

from app.modules.documents.ooxml_guard import validate_ooxml_archive
from app.modules.documents.ports.parser import (
    ExcelCellProvenance,
    ParsedBlock,
    ParsedDocument,
    ParsedTable,
    ParsedTableCell,
)

PARSER_NAME = "supplierpilot-excel-parser"
PARSER_VERSION = "1.1.0"

_EXCEL_ERRORS = frozenset({"#DIV/0!", "#N/A", "#NAME?", "#NULL!", "#NUM!", "#REF!", "#VALUE!", "#GETTING_DATA"})
_MAX_SHEETS = 100
_MAX_ROWS_PER_SHEET = 20_000
_MAX_COLS_PER_SHEET = 200


@dataclass(frozen=True)
class MergeRegion:
    ref: str
    min_col: int
    min_row: int
    max_col: int
    max_row: int

    @property
    def anchor_ref(self) -> str:
        return f"{get_column_letter(self.min_col)}{self.min_row}"

    @property
    def row_span(self) -> int:
        return self.max_row - self.min_row + 1

    @property
    def col_span(self) -> int:
        return self.max_col - self.min_col + 1


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _extract_sheet_merges_stage1(xlsx_path: Path) -> tuple[dict[str, list[MergeRegion]], list[str]]:
    """Stage 1: Resolve workbook sheet names -> target XML paths via rels and stream `<mergeCell>` refs."""
    warnings: list[str] = []
    sheet_merges: dict[str, list[MergeRegion]] = {}

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            return sheet_merges, ["Missing xl/workbook.xml; merge map unavailable"]

        # Map rId -> Target from xl/_rels/workbook.xml.rels
        rid_to_target: dict[str, str] = {}
        rels_path = "xl/_rels/workbook.xml.rels"
        if rels_path in names:
            with zf.open(rels_path) as rels_stream:
                for _, elem in ET.iterparse(rels_stream, events=("end",)):
                    if _local_name(elem.tag) == "Relationship":
                        rid = elem.attrib.get("Id")
                        target = elem.attrib.get("Target")
                        if rid and target:
                            norm = posixpath.normpath(
                                posixpath.join("xl", target.lstrip("/"))
                                if not target.startswith("/xl/")
                                else target.lstrip("/")
                            )
                            rid_to_target[rid] = norm
                    elem.clear()

        # Map sheet name -> target xml path
        sheet_targets: list[tuple[str, str]] = []
        with zf.open("xl/workbook.xml") as wb_stream:
            for _, elem in ET.iterparse(wb_stream, events=("end",)):
                if _local_name(elem.tag) == "sheet":
                    name = elem.attrib.get("name", "")
                    rid = None
                    for k, v in elem.attrib.items():
                        if k == "r:id" or k.endswith("}id"):
                            rid = v
                            break
                    if name and rid and rid in rid_to_target:
                        sheet_targets.append((name, rid_to_target[rid]))
                elem.clear()

        for sheet_name, target_path in sheet_targets[:_MAX_SHEETS]:
            merges: list[MergeRegion] = []
            occupied: set[tuple[int, int]] = set()
            if target_path not in names:
                warnings.append(f"Sheet target XML missing for {sheet_name}: {target_path}")
                sheet_merges[sheet_name] = merges
                continue

            with zf.open(target_path) as sheet_stream:
                for _, elem in ET.iterparse(sheet_stream, events=("end",)):
                    if _local_name(elem.tag) == "mergeCell":
                        ref = elem.attrib.get("ref", "").strip()
                        if ref:
                            try:
                                min_col, min_row, max_col, max_row = range_boundaries(ref)
                                if (
                                    min_col < 1
                                    or min_row < 1
                                    or max_col > _MAX_COLS_PER_SHEET
                                    or max_row > _MAX_ROWS_PER_SHEET
                                    or max_col < min_col
                                    or max_row < min_row
                                ):
                                    warnings.append(f"Out-of-bounds mergeCell {ref} in {sheet_name}")
                                else:
                                    # Check overlap conflict
                                    conflict = False
                                    coords: list[tuple[int, int]] = []
                                    if (max_row - min_row + 1) * (max_col - min_col + 1) <= 5000:
                                        for r in range(min_row, max_row + 1):
                                            for c in range(min_col, max_col + 1):
                                                if (r, c) in occupied:
                                                    conflict = True
                                                    break
                                                coords.append((r, c))
                                            if conflict:
                                                break
                                    if conflict:
                                        warnings.append(f"Overlapping mergeCell {ref} in {sheet_name}")
                                    else:
                                        occupied.update(coords)
                                        merges.append(
                                            MergeRegion(
                                                ref=ref,
                                                min_col=min_col,
                                                min_row=min_row,
                                                max_col=max_col,
                                                max_row=max_row,
                                            )
                                        )
                            except Exception:  # noqa: BLE001
                                warnings.append(f"Malformed mergeCell ref '{ref}' in {sheet_name}")
                    elem.clear()
            sheet_merges[sheet_name] = merges

    return sheet_merges, warnings


def _render_markdown_table(headers: list[str], rows: list[list[str]], max_rows: int = 50) -> str:
    if not rows:
        return ""
    col_count = max(len(headers), max((len(r) for r in rows), default=0))
    if col_count == 0:
        return ""
    hdr = [(headers[i] if i < len(headers) else f"Col {i + 1}").replace("|", "\\|") for i in range(col_count)]
    lines = ["| " + " | ".join(hdr) + " |", "| " + " | ".join(["---"] * col_count) + " |"]
    for row in rows[:max_rows]:
        padded = [(row[i] if i < len(row) else "").replace("|", "\\|").replace("\n", " ") for i in range(col_count)]
        lines.append("| " + " | ".join(padded) + " |")
    if len(rows) > max_rows:
        lines.append(f"<!-- truncated {len(rows) - max_rows} additional rows in markdown preview -->")
    return "\n".join(lines)


def parse_xlsx(file_path: Path, *, document_sha256: str) -> ParsedDocument:
    """Two-stage safe streaming .xlsx parser."""
    validate_ooxml_archive(file_path, ".xlsx")
    sheet_merges, warnings = _extract_sheet_merges_stage1(file_path)

    wb_formula = openpyxl.load_workbook(file_path, read_only=True, data_only=False)
    wb_cached = openpyxl.load_workbook(file_path, read_only=True, data_only=True)

    blocks: list[ParsedBlock] = []
    tables: list[ParsedTable] = []

    try:
        sheet_names = list(wb_formula.sheetnames)
        if len(sheet_names) > _MAX_SHEETS:
            warnings.append(f"Workbook has {len(sheet_names)} sheets; truncated to {_MAX_SHEETS}")
            sheet_names = sheet_names[:_MAX_SHEETS]

        for s_idx, sheet_name in enumerate(sheet_names):
            ws_f = wb_formula[sheet_name]
            ws_c = wb_cached[sheet_name]

            merges = sheet_merges.get(sheet_name, [])
            anchor_map: dict[tuple[int, int], MergeRegion] = {}
            covered_to_anchor: dict[tuple[int, int], MergeRegion] = {}
            for m in merges:
                anchor_map[(m.min_row, m.min_col)] = m
                if (m.max_row - m.min_row + 1) * (m.max_col - m.min_col + 1) <= 5000:
                    for r in range(m.min_row, m.max_row + 1):
                        for c in range(m.min_col, m.max_col + 1):
                            covered_to_anchor[(r, c)] = m

            anchor_values: dict[tuple[int, int], str | None] = {}
            parsed_cells: list[ParsedTableCell] = []
            cell_provenances: list[dict] = []
            display_rows: list[list[str]] = []
            text_lines: list[str] = []
            physical_rows: list[int] = []

            iter_f = ws_f.iter_rows(values_only=True)
            iter_c = ws_c.iter_rows(values_only=True)

            max_cols_seen = 0
            row_idx = 0
            for raw_row_f, raw_row_c in zip(iter_f, iter_c, strict=False):
                row_idx += 1
                if row_idx > _MAX_ROWS_PER_SHEET:
                    warnings.append(f"Sheet '{sheet_name}' exceeded {_MAX_ROWS_PER_SHEET} rows; truncated")
                    break

                row_len = min(max(len(raw_row_f), len(raw_row_c)), _MAX_COLS_PER_SHEET)
                max_cols_seen = max(max_cols_seen, row_len)
                row_display: list[str] = []
                non_empty: list[str] = []
                row_has_data = False

                for col_idx in range(1, row_len + 1):
                    val_f = raw_row_f[col_idx - 1] if col_idx - 1 < len(raw_row_f) else None
                    val_c = raw_row_c[col_idx - 1] if col_idx - 1 < len(raw_row_c) else None

                    merge_region = covered_to_anchor.get((row_idx, col_idx))
                    is_anchor = (row_idx, col_idx) in anchor_map
                    is_merged_non_anchor = merge_region is not None and not is_anchor

                    formula_expr: str | None = None
                    cached_value: str | None = None
                    cache_status: str = "not_formula"

                    if isinstance(val_f, str) and val_f.startswith("="):
                        formula_expr = val_f
                        if val_c is None:
                            cache_status = "missing"
                            cached_value = None
                        elif isinstance(val_c, str) and val_c.upper() in _EXCEL_ERRORS:
                            cache_status = "error"
                            cached_value = str(val_c)
                        else:
                            cache_status = "present_unverified"
                            cached_value = str(val_c)
                        raw_str = cached_value if cached_value is not None else f"[FORMULA_CACHE_MISSING: {formula_expr}]"
                    else:
                        if val_f is None:
                            raw_str = None
                        else:
                            raw_str = (
                                val_f.date().isoformat()
                                if isinstance(val_f, datetime) and val_f.time() == time.min
                                else str(val_f)
                            )

                    if is_anchor:
                        anchor_values[(row_idx, col_idx)] = raw_str

                    if is_merged_non_anchor and merge_region is not None:
                        anchor_val = anchor_values.get((merge_region.min_row, merge_region.min_col))
                        derived_display = anchor_val
                        raw_anchor_value = anchor_val
                    else:
                        derived_display = raw_str
                        raw_anchor_value = raw_str

                    if raw_str is not None or derived_display is not None or formula_expr is not None:
                        row_has_data = True
                        cell_ref = f"{get_column_letter(col_idx)}{row_idx}"
                        prov = ExcelCellProvenance(
                            sheet_name=sheet_name,
                            sheet_index=s_idx,
                            cell_ref=cell_ref,
                            row=row_idx,
                            col=col_idx,
                            merge_span=merge_region.ref if merge_region else None,
                            merge_anchor_ref=merge_region.anchor_ref if merge_region else None,
                            raw_anchor_value=raw_anchor_value,
                            derived_display_value=derived_display,
                            formula_expr=formula_expr,
                            cached_value=cached_value,
                            cache_status=cache_status,  # type: ignore[arg-type]
                            derived_from_conversion=False,
                        )
                        cell_provenances.append(prov.model_dump())
                        parsed_cells.append(
                            ParsedTableCell(
                                row=row_idx - 1,
                                col=col_idx - 1,
                                row_span=merge_region.row_span if is_anchor and merge_region else 1,
                                col_span=merge_region.col_span if is_anchor and merge_region else 1,
                                text=derived_display or "",
                                extraction_method="openpyxl",
                                formula_expr=formula_expr,
                                cached_value=cached_value,
                                cache_status=cache_status,  # type: ignore[arg-type]
                                raw_anchor_value=raw_anchor_value,
                                merge_span=merge_region.ref if merge_region else None,
                            )
                        )
                    row_display.append(derived_display or "")
                    if derived_display:
                        # Escape row delimiters and exclude formula caches from exact matches.
                        value = " ".join(derived_display.splitlines()).replace("|", "｜")
                        if formula_expr:
                            value = "[formula] " + value
                        non_empty.append(f"{get_column_letter(col_idx)}{row_idx}={value}")

                if row_has_data:
                    display_rows.append(row_display)
                    if non_empty:
                        physical_rows.append(row_idx)
                        text_lines.append(" | ".join(non_empty))

            headers = display_rows[0] if display_rows else []
            data_rows = display_rows[1:] if len(display_rows) > 1 else display_rows
            table_id = f"xlsx-sheet-{s_idx}"
            md_preview = _render_markdown_table(headers, data_rows)

            tables.append(
                ParsedTable(
                    table_id=table_id,
                    title=sheet_name,
                    sheet_name=sheet_name,
                    headers=headers,
                    cells=parsed_cells,
                    row_count=row_idx,
                    col_count=max_cols_seen,
                    provenance={
                        "contract_version": "1.0",
                        "locator_kind": "excel_sheet",
                        "sheet_name": sheet_name,
                        "sheet_index": s_idx,
                        "merge_count": len(merges),
                        "cells": cell_provenances[:2000],
                    },
                    markdown_preview=md_preview,
                )
            )
            # Emit row-window blocks with exact row/cell range provenance (ADR-005/ADR-006)
            row_window = 20
            if not text_lines:
                blocks.append(
                    ParsedBlock(
                        block_id=f"sheet-{s_idx}-empty",
                        node_type="excel_sheet",
                        content=f"Sheet: {sheet_name} (empty)",
                        sheet_name=sheet_name,
                        source_type="spreadsheet",
                        provenance={
                            "contract_version": "1.0",
                            "locator_kind": "excel_range",
                            "precise_locatable": True,
                            "sheet_name": sheet_name,
                            "sheet_index": s_idx,
                            "cell_range": "A1:A1",
                        },
                    )
                )
            else:
                last_col_letter = get_column_letter(max(max_cols_seen, 1))
                for start_i in range(0, len(text_lines), row_window):
                    slice_lines = text_lines[start_i : start_i + row_window]
                    r_start = physical_rows[start_i]
                    r_end = physical_rows[start_i + len(slice_lines) - 1]
                    cell_range = f"A{r_start}:{last_col_letter}{r_end}"
                    blocks.append(
                        ParsedBlock(
                            block_id=f"sheet-{s_idx}-r{r_start}-{r_end}",
                            node_type="excel_sheet",
                            content=f"Sheet: {sheet_name} ({cell_range})\n" + "\n".join(slice_lines),
                            sheet_name=sheet_name,
                            source_type="spreadsheet",
                            provenance={
                                "contract_version": "1.0",
                                "locator_kind": "excel_range",
                                "precise_locatable": True,
                                "sheet_name": sheet_name,
                                "sheet_index": s_idx,
                                "row_start": r_start,
                                "row_end": r_end,
                                "cell_range": cell_range,
                                "merge_spans": [m.ref for m in merges],
                            },
                        )
                    )
    finally:
        wb_formula.close()
        wb_cached.close()

    return ParsedDocument(
        document_sha256=document_sha256,
        detected_mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        parser_name=PARSER_NAME,
        parser_version=PARSER_VERSION,
        parse_status="complete" if not warnings else "partial",
        page_count=len(tables),
        blocks=blocks,
        tables=tables,
        warnings=warnings,
    )


def parse_xls_legacy(file_path: Path, *, document_sha256: str) -> ParsedDocument:
    """Isolated legacy `.xls` adapter via `xlrd` (explicitly marked `derived_from_conversion=True`)."""
    import xlrd

    warnings = ["Legacy binary .xls parsed via xlrd adapter; cell formulas are unavailable (values only)."]
    wb = xlrd.open_workbook(str(file_path), formatting_info=False)
    blocks: list[ParsedBlock] = []
    tables: list[ParsedTable] = []

    for s_idx, sheet in enumerate(wb.sheets()[:_MAX_SHEETS]):
        parsed_cells: list[ParsedTableCell] = []
        display_rows: list[list[str]] = []
        text_lines: list[str] = []
        nrows = min(sheet.nrows, _MAX_ROWS_PER_SHEET)
        ncols = min(sheet.ncols, _MAX_COLS_PER_SHEET)
        for r in range(nrows):
            row_vals: list[str] = []
            for c in range(ncols):
                val = sheet.cell_value(r, c)
                sval = "" if val is None else str(val)
                row_vals.append(sval)
                if sval:
                    parsed_cells.append(
                        ParsedTableCell(
                            row=r,
                            col=c,
                            text=sval,
                            extraction_method="xlrd",
                            raw_anchor_value=sval,
                        )
                    )
            if any(row_vals):
                display_rows.append(row_vals)
                text_lines.append(" | ".join(v for v in row_vals if v))

        headers = display_rows[0] if display_rows else []
        tables.append(
            ParsedTable(
                table_id=f"xls-sheet-{s_idx}",
                title=sheet.name,
                sheet_name=sheet.name,
                headers=headers,
                cells=parsed_cells,
                row_count=nrows,
                col_count=ncols,
                provenance={
                    "contract_version": "1.0",
                    "locator_kind": "excel_sheet",
                    "sheet_name": sheet.name,
                    "sheet_index": s_idx,
                    "derived_from_conversion": True,
                },
                markdown_preview=_render_markdown_table(headers, display_rows[1:] if len(display_rows) > 1 else display_rows),
            )
        )
        blocks.append(
            ParsedBlock(
                block_id=f"xls-sheet-{s_idx}",
                node_type="excel_sheet",
                content=f"Sheet (legacy .xls): {sheet.name}\n" + "\n".join(text_lines),
                sheet_name=sheet.name,
                source_type="spreadsheet",
                provenance={
                    "contract_version": "1.0",
                    "locator_kind": "excel_sheet",
                    "precise_locatable": False,
                    "sheet_name": sheet.name,
                    "sheet_index": s_idx,
                    "derived_from_conversion": True,
                },
            )
        )

    return ParsedDocument(
        document_sha256=document_sha256,
        detected_mime="application/vnd.ms-excel",
        parser_name=f"{PARSER_NAME}-xls",
        parser_version=PARSER_VERSION,
        parse_status="partial",
        page_count=len(tables),
        blocks=blocks,
        tables=tables,
        warnings=warnings,
    )


__all__ = ["column_index_from_string", "coordinate_from_string", "parse_xls_legacy", "parse_xlsx"]
