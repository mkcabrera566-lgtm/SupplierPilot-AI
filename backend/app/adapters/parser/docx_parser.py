"""Safe python-docx parser preserving structural provenance (ADR-005).

Explicitly records `part`, `structure_path`, table row/col/merge spans, and `unparsed_elements`.
Never claims guaranteed page numbers for DOCX files (`page_number_guaranteed = False`).
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from app.modules.documents.ooxml_guard import validate_ooxml_archive
from app.modules.documents.ports.parser import (
    DocxProvenance,
    ParsedBlock,
    ParsedDocument,
    ParsedTable,
    ParsedTableCell,
)

PARSER_NAME = "supplierpilot-docx-parser"
PARSER_VERSION = "1.0.0"


def _cell_grid_span(tc) -> int:
    tc_pr = tc.find(qn("w:tcPr"))
    if tc_pr is None:
        return 1
    grid_span = tc_pr.find(qn("w:gridSpan"))
    if grid_span is None:
        return 1
    try:
        return max(1, int(grid_span.attrib.get(qn("w:val"), "1")))
    except ValueError:
        return 1


def _cell_vmerge_state(tc) -> str | None:
    tc_pr = tc.find(qn("w:tcPr"))
    if tc_pr is None:
        return None
    vm = tc_pr.find(qn("w:vMerge"))
    if vm is None:
        return None
    val = vm.attrib.get(qn("w:val"))
    return "restart" if val == "restart" else "continue"


def parse_docx(file_path: Path, *, document_sha256: str) -> ParsedDocument:
    validate_ooxml_archive(file_path, ".docx")
    doc = Document(str(file_path))

    blocks: list[ParsedBlock] = []
    tables: list[ParsedTable] = []
    unparsed: list[dict] = []
    warnings: list[str] = []

    current_heading_id: str | None = None

    # 1. Headers & Footers
    for sec_idx, section in enumerate(doc.sections):
        for part_name, container in (("header", section.header), ("footer", section.footer)):
            if container is None:
                continue
            for p_idx, para in enumerate(container.paragraphs):
                txt = para.text.strip()
                if not txt:
                    continue
                prov = DocxProvenance(
                    part=part_name,  # type: ignore[arg-type]
                    structure_path=f"section[{sec_idx}].{part_name}.p[{p_idx}]",
                    paragraph_index=p_idx,
                )
                blocks.append(
                    ParsedBlock(
                        block_id=f"{part_name}-{sec_idx}-p-{p_idx}",
                        node_type="paragraph",
                        content=txt,
                        source_type="docx",
                        provenance=prov.model_dump(),
                    )
                )

    # 2. Body paragraphs & tables in document order
    body = doc.element.body
    para_counter = 0
    table_counter = 0

    for child in body:
        tag = child.tag
        if tag == qn("w:p"):
            txt = "".join(child.itertext()).strip()
            style_el = child.find("./w:pPr/w:pStyle", child.nsmap) if hasattr(child, "nsmap") else None
            style_name = ""
            if style_el is not None:
                style_name = style_el.attrib.get(qn("w:val"), "")
            is_heading = style_name.lower().startswith("heading") or style_name.lower().startswith("title")

            # Track embedded drawings/images as unparsed elements requiring visual review
            drawings = child.findall(".//" + qn("w:drawing"))
            if drawings:
                unparsed.append(
                    {
                        "part": "body",
                        "structure_path": f"body.p[{para_counter}]",
                        "element_type": "drawing_or_image",
                        "count": len(drawings),
                        "precise_locatable": False,
                    }
                )

            if txt:
                block_id = f"body-p-{para_counter}"
                prov = DocxProvenance(
                    part="body",
                    structure_path=f"body.p[{para_counter}]",
                    paragraph_index=para_counter,
                )
                blocks.append(
                    ParsedBlock(
                        block_id=block_id,
                        node_type="heading" if is_heading else "paragraph",
                        content=txt,
                        parent_block_id=None if is_heading else current_heading_id,
                        source_type="docx",
                        provenance=prov.model_dump(),
                    )
                )
                if is_heading:
                    current_heading_id = block_id
            para_counter += 1

        elif tag == qn("w:tbl"):
            tbl_idx = table_counter
            table_counter += 1
            rows_xml = child.findall(qn("w:tr"))
            parsed_cells: list[ParsedTableCell] = []
            row_texts: list[list[str]] = []
            col_count = 0

            # Track active vMerge anchors by logical col index
            vmerge_anchors: dict[int, ParsedTableCell] = {}

            for r_idx, tr in enumerate(rows_xml):
                tcs = tr.findall(qn("w:tc"))
                c_idx = 0
                row_vals: list[str] = []
                for tc in tcs:
                    cspan = _cell_grid_span(tc)
                    vstate = _cell_vmerge_state(tc)
                    cell_text = "\n".join(
                        "".join(p.itertext()).strip()
                        for p in tc.findall(qn("w:p"))
                        if "".join(p.itertext()).strip()
                    ).strip()

                    if vstate == "continue" and c_idx in vmerge_anchors:
                        vmerge_anchors[c_idx].row_span += 1
                        row_vals.append(vmerge_anchors[c_idx].text)
                    else:
                        cell_obj = ParsedTableCell(
                            row=r_idx,
                            col=c_idx,
                            row_span=1,
                            col_span=cspan,
                            text=cell_text,
                            extraction_method="python_docx",
                            raw_anchor_value=cell_text,
                        )
                        parsed_cells.append(cell_obj)
                        row_vals.append(cell_text)
                        if vstate == "restart":
                            vmerge_anchors[c_idx] = cell_obj
                        else:
                            vmerge_anchors.pop(c_idx, None)
                    c_idx += cspan
                col_count = max(col_count, c_idx)
                row_texts.append(row_vals)

            headers = row_texts[0] if row_texts else []
            md_lines: list[str] = []
            if row_texts and col_count > 0:
                hdr = [(headers[i] if i < len(headers) else f"Col {i + 1}").replace("|", "\\|") for i in range(col_count)]
                md_lines.append("| " + " | ".join(hdr) + " |")
                md_lines.append("| " + " | ".join(["---"] * col_count) + " |")
                for row_vals in row_texts[1:]:
                    padded = [(row_vals[i] if i < len(row_vals) else "").replace("|", "\\|").replace("\n", " ") for i in range(col_count)]
                    md_lines.append("| " + " | ".join(padded) + " |")

            prov = DocxProvenance(
                part="body",
                structure_path=f"body.tbl[{tbl_idx}]",
                table_index=tbl_idx,
            )
            table_id = f"docx-tbl-{tbl_idx}"
            tables.append(
                ParsedTable(
                    table_id=table_id,
                    page=None,
                    headers=headers,
                    cells=parsed_cells,
                    row_count=len(rows_xml),
                    col_count=col_count,
                    provenance=prov.model_dump(),
                    markdown_preview="\n".join(md_lines),
                )
            )
            blocks.append(
                ParsedBlock(
                    block_id=table_id,
                    node_type="table",
                    content="\n".join(md_lines) if md_lines else "\n".join(" | ".join(r) for r in row_texts),
                    parent_block_id=current_heading_id,
                    source_type="docx",
                    provenance=prov.model_dump(),
                )
            )

    if unparsed:
        warnings.append(f"Document contains {len(unparsed)} non-text drawing/image element(s) recorded in unparsed_elements.")

    return ParsedDocument(
        document_sha256=document_sha256,
        detected_mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        parser_name=PARSER_NAME,
        parser_version=PARSER_VERSION,
        parse_status="complete" if not unparsed else "partial",
        page_count=0,  # ADR-005: DOCX has no fixed page number guarantee
        blocks=blocks,
        tables=tables,
        unparsed_elements=unparsed,
        warnings=warnings,
    )
