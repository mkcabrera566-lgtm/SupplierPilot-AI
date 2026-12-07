"""License-clean PDF parser using pypdfium2 + pdfplumber + optional offline OCRPort (ADR-005).

Zero AGPL dependencies (no PyMuPDF/fitz).
Outputs CanonicalProvenance v1 coordinates:
- page: 1-based
- coord_unit: 'pdf_points' (1/72 inch)
- coord_origin: 'bottom_left' relative to reference_box ('crop_box')
- rotation_deg in {0, 90, 180, 270}
- Native text and OCR text are stored separately (OCR never overwrites native text).
"""

from __future__ import annotations

import contextlib
import io
import math
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium

from app.modules.documents.ports.parser import (
    OCRPort,
    ParsedBlock,
    ParsedDocument,
    ParsedTable,
    ParsedTableCell,
    PdfCoordinateRegion,
    PdfPageGeometry,
    PdfProvenance,
)

PARSER_NAME = "supplierpilot-pdf-parser"
PARSER_VERSION = "1.0.0"

_DEFAULT_RENDER_DPI = 150
_MAX_RENDER_PIXELS = 12_000_000  # ~12 MP hard cap per page to prevent OOM
_MAX_PAGES = 500
_OCR_MIN_VALID_CHARS = 25
_OCR_GARBLED_RATIO_THRESHOLD = 0.20
_OCR_VISUAL_REVIEW_CONFIDENCE = 0.85


def compute_image_to_pdf_matrix(
    crop_box: tuple[float, float, float, float],
    rotation_deg: int,
    scale: float,
) -> list[float]:
    """Return affine matrix [a, b, c, d, e, f] mapping rendered pixel (px, py) to crop_box-relative
    bottom-left PDF points (x_rel, y_rel):
        x_rel = a * px + c * py + e
        y_rel = b * px + d * py + f
    Verified empirically across 0/90/180/270 rotations on pypdfium2.
    """
    w = max(crop_box[2] - crop_box[0], 1.0)
    h = max(crop_box[3] - crop_box[1], 1.0)
    inv = 1.0 / scale
    rot = rotation_deg % 360
    if rot == 0:
        return [inv, 0.0, 0.0, -inv, 0.0, h]
    if rot == 90:
        return [0.0, inv, inv, 0.0, 0.0, 0.0]
    if rot == 180:
        return [-inv, 0.0, 0.0, inv, w, 0.0]
    if rot == 270:
        return [0.0, -inv, -inv, 0.0, w, h]
    return [inv, 0.0, 0.0, -inv, 0.0, h]


def apply_affine(matrix: list[float], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = matrix
    return (round(a * x + c * y + e, 2), round(b * x + d * y + f, 2))


def _clamp_bbox(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    w: float,
    h: float,
) -> tuple[float, float, float, float]:
    lx0, lx1 = sorted((x0, x1))
    ly0, ly1 = sorted((y0, y1))
    return (
        max(0.0, min(w, lx0)),
        max(0.0, min(h, ly0)),
        max(0.0, min(w, lx1)),
        max(0.0, min(h, ly1)),
    )


def _assess_page_text_quality(text: str) -> tuple[bool, str | None]:
    """Decide whether a page needs OCR fallback based on valid character count and garbled ratio."""
    stripped = "".join(ch for ch in text if not ch.isspace())
    if len(stripped) < _OCR_MIN_VALID_CHARS:
        return True, f"low_native_text ({len(stripped)} chars)"
    garbled = sum(1 for ch in stripped if ch == "\ufffd" or ord(ch) < 32)
    ratio = garbled / max(len(stripped), 1)
    if ratio >= _OCR_GARBLED_RATIO_THRESHOLD:
        return True, f"high_garbled_ratio ({ratio:.2f})"
    return False, None


def _extract_native_text_blocks(
    page,
    *,
    page_num: int,
    crop_box: tuple[float, float, float, float],
    media_box: tuple[float, float, float, float],
    rotation_deg: int,
) -> tuple[str, list[ParsedBlock]]:
    """Extract native PDF text lines and crop_box-relative bottom-left bounding boxes via pypdfium2."""
    textpage = page.get_textpage()
    try:
        full_text = textpage.get_text_bounded() or ""
        n_chars = textpage.count_chars()
        cx0, cy0, cx1, cy1 = crop_box
        w = max(cx1 - cx0, 1.0)
        h = max(cy1 - cy0, 1.0)

        # Group characters into lines by line-break or vertical discontinuity
        blocks: list[ParsedBlock] = []
        if n_chars <= 0 or not full_text.strip():
            return full_text, blocks

        # Build paragraph/line spans using charboxes
        current_chars: list[str] = []
        min_x = math.inf
        min_y = math.inf
        max_x = -math.inf
        max_y = -math.inf
        para_idx = 0

        def _flush():
            nonlocal current_chars, min_x, min_y, max_x, max_y, para_idx
            txt = "".join(current_chars).strip()
            if txt:
                if math.isfinite(min_x):
                    bbox = _clamp_bbox(min_x - cx0, min_y - cy0, max_x - cx0, max_y - cy0, w, h)
                else:
                    bbox = (0.0, 0.0, round(w, 2), round(h, 2))
                region = PdfCoordinateRegion(bbox=bbox, source_type="native_text")
                prov = PdfProvenance(
                    page=page_num,
                    crop_box=crop_box,
                    media_box=media_box,
                    rotation_deg=rotation_deg,  # type: ignore[arg-type]
                    regions=[region],
                    source_type="native_text",
                )
                blocks.append(
                    ParsedBlock(
                        block_id=f"pdf-p{page_num}-b{para_idx}",
                        node_type="paragraph",
                        content=txt,
                        page=page_num,
                        source_type="native_text",
                        provenance=prov.model_dump(),
                    )
                )
                para_idx += 1
            current_chars = []
            min_x = math.inf
            min_y = math.inf
            max_x = -math.inf
            max_y = -math.inf

        newline_streak = 0
        # Read full text string once; align charboxes by index when lengths match
        raw_chars = textpage.get_text_range(0, n_chars) or ""
        limit = min(n_chars, len(raw_chars))
        for idx in range(limit):
            ch = raw_chars[idx]
            if ch in ("\r", "\n"):
                if ch == "\n":
                    newline_streak += 1
                    if newline_streak >= 2 or len(current_chars) >= 800:
                        _flush()
                    else:
                        current_chars.append("\n")
                continue
            newline_streak = 0
            current_chars.append(ch)
            if not ch.isspace():
                with contextlib.suppress(Exception):
                    left, bottom, right, top = textpage.get_charbox(idx)
                    if right >= left and top >= bottom:
                        min_x = min(min_x, left)
                        min_y = min(min_y, bottom)
                        max_x = max(max_x, right)
                        max_y = max(max_y, top)
            if len(current_chars) >= 1200:
                _flush()
        _flush()
        return full_text, blocks
    finally:
        textpage.close()


def _extract_plumber_tables(
    plumber_page,
    *,
    page_num: int,
    crop_box: tuple[float, float, float, float],
    media_box: tuple[float, float, float, float],
    rotation_deg: int,
) -> tuple[list[ParsedTable], list[ParsedBlock]]:
    """Extract structured tables via pdfplumber and map bboxes into CanonicalProvenance v1."""
    tables: list[ParsedTable] = []
    blocks: list[ParsedBlock] = []
    cx0, cy0, cx1, cy1 = crop_box
    w = max(cx1 - cx0, 1.0)
    h = max(cy1 - cy0, 1.0)
    # pdfplumber uses display-oriented top-left coords at 72 dpi (scale=1.0)
    mat_72 = compute_image_to_pdf_matrix(crop_box, rotation_deg, scale=1.0)

    found = plumber_page.find_tables() or []
    for t_idx, tbl in enumerate(found):
        extracted = tbl.extract() or []
        if not extracted:
            continue
        tbbox = tbl.bbox  # (x0, top, x1, bottom) in pdfplumber 72dpi display coords
        p1 = apply_affine(mat_72, tbbox[0], tbbox[1])
        p2 = apply_affine(mat_72, tbbox[2], tbbox[3])
        norm_tbbox = _clamp_bbox(p1[0], p1[1], p2[0], p2[1], w, h)

        parsed_cells: list[ParsedTableCell] = []
        row_texts: list[list[str]] = []
        col_count = max((len(r) for r in extracted), default=0)
        plumber_rows = getattr(tbl, "rows", None) or []

        for r_idx, row in enumerate(extracted):
            rvals: list[str] = []
            raw_cell_boxes = (
                plumber_rows[r_idx].cells
                if r_idx < len(plumber_rows) and getattr(plumber_rows[r_idx], "cells", None)
                else []
            )
            for c_idx, cell_val in enumerate(row):
                txt = (cell_val or "").strip()
                rvals.append(txt)
                cell_box = raw_cell_boxes[c_idx] if c_idx < len(raw_cell_boxes) else None
                if cell_box is not None and len(cell_box) == 4:
                    cp1 = apply_affine(mat_72, cell_box[0], cell_box[1])
                    cp2 = apply_affine(mat_72, cell_box[2], cell_box[3])
                    cell_region_box = _clamp_bbox(cp1[0], cp1[1], cp2[0], cp2[1], w, h)
                else:
                    cell_region_box = norm_tbbox
                parsed_cells.append(
                    ParsedTableCell(
                        row=r_idx,
                        col=c_idx,
                        text=txt,
                        source_regions=[PdfCoordinateRegion(bbox=cell_region_box, source_type="table_cell")],
                        extraction_method="pdfplumber",
                        raw_anchor_value=txt,
                    )
                )
            row_texts.append(rvals)

        headers = row_texts[0] if row_texts else []
        md_lines: list[str] = []
        if row_texts and col_count > 0:
            hdr = [(headers[i] if i < len(headers) else f"Col {i + 1}").replace("|", "\\|") for i in range(col_count)]
            md_lines.append("| " + " | ".join(hdr) + " |")
            md_lines.append("| " + " | ".join(["---"] * col_count) + " |")
            for rv in row_texts[1:]:
                padded = [(rv[i] if i < len(rv) else "").replace("|", "\\|").replace("\n", " ") for i in range(col_count)]
                md_lines.append("| " + " | ".join(padded) + " |")

        table_id = f"pdf-p{page_num}-tbl{t_idx}"
        prov = PdfProvenance(
            page=page_num,
            crop_box=crop_box,
            media_box=media_box,
            rotation_deg=rotation_deg,  # type: ignore[arg-type]
            regions=[PdfCoordinateRegion(bbox=norm_tbbox, source_type="table_cell")],
            source_type="table_cell",
        )
        tables.append(
            ParsedTable(
                table_id=table_id,
                page=page_num,
                headers=headers,
                cells=parsed_cells,
                row_count=len(extracted),
                col_count=col_count,
                provenance=prov.model_dump(),
                markdown_preview="\n".join(md_lines),
            )
        )
        blocks.append(
            ParsedBlock(
                block_id=table_id,
                node_type="table",
                content="\n".join(md_lines),
                page=page_num,
                source_type="table_cell",
                provenance=prov.model_dump(),
            )
        )
    return tables, blocks


def parse_pdf(
    file_path: Path,
    *,
    document_sha256: str,
    ocr_engine: OCRPort | None = None,
    enable_ocr: bool = False,
    render_dpi: int = _DEFAULT_RENDER_DPI,
) -> ParsedDocument:
    """Parse PDF via pypdfium2 + pdfplumber + optional offline RapidOCR."""
    pages_geo: list[PdfPageGeometry] = []
    blocks: list[ParsedBlock] = []
    tables: list[ParsedTable] = []
    warnings: list[str] = []
    page_failures = 0
    table_failures = 0
    truncated = False
    ocr_unavailable_pages = 0
    ocr_model_version: str | None = None

    pdf_doc = pdfium.PdfDocument(str(file_path))
    try:
        raw_total_pages = len(pdf_doc)
        total_pages = raw_total_pages
        if raw_total_pages > _MAX_PAGES:
            truncated = True
            warnings.append(
                f"PDF has {raw_total_pages} pages; truncated after page {_MAX_PAGES} (pages {_MAX_PAGES + 1}..{raw_total_pages} omitted)"
            )
            total_pages = _MAX_PAGES

        plumber_doc = None
        try:
            plumber_doc = pdfplumber.open(str(file_path))
        except Exception as exc:  # noqa: BLE001
            table_failures += 1
            warnings.append(f"pdfplumber table extraction unavailable: {type(exc).__name__}")

        try:
            for idx in range(total_pages):
                page_num = idx + 1
                try:
                    page = pdf_doc[idx]
                    mb = tuple(round(float(v), 2) for v in page.get_mediabox())
                    raw_cb = page.get_cropbox()
                    cb = tuple(round(float(v), 2) for v in (raw_cb if raw_cb else mb))
                    rot_raw = int(page.get_rotation() or 0) % 360
                    rot = rot_raw if rot_raw in (0, 90, 180, 270) else 0

                    w = max(cb[2] - cb[0], 1.0)
                    h = max(cb[3] - cb[1], 1.0)

                    # Extract native text first (never overwritten by OCR)
                    native_text, native_blocks = _extract_native_text_blocks(
                        page,
                        page_num=page_num,
                        crop_box=cb,  # type: ignore[arg-type]
                        media_box=mb,  # type: ignore[arg-type]
                        rotation_deg=rot,
                    )
                    blocks.extend(native_blocks)

                    # Extract tables via pdfplumber when available
                    if plumber_doc is not None and idx < len(plumber_doc.pages):
                        try:
                            p_tables, p_tblocks = _extract_plumber_tables(
                                plumber_doc.pages[idx],
                                page_num=page_num,
                                crop_box=cb,  # type: ignore[arg-type]
                                media_box=mb,  # type: ignore[arg-type]
                                rotation_deg=rot,
                            )
                            tables.extend(p_tables)
                            blocks.extend(p_tblocks)
                        except Exception as exc:  # noqa: BLE001
                            table_failures += 1
                            warnings.append(f"Page {page_num} table extraction failed: {type(exc).__name__}")

                    # Page-level text quality check -> selective OCR routing
                    used_dpi: int | None = None
                    img_to_pdf: list[float] | None = None
                    needs_ocr, ocr_reason = _assess_page_text_quality(native_text)
                    if enable_ocr and needs_ocr and ocr_engine is not None:
                        # Clamp DPI so rendered pixel count never exceeds _MAX_RENDER_PIXELS
                        scale = render_dpi / 72.0
                        est_pixels = (w * scale) * (h * scale)
                        if est_pixels > _MAX_RENDER_PIXELS:
                            scale = math.sqrt(_MAX_RENDER_PIXELS / max(w * h, 1.0))
                            used_dpi = max(72, round(scale * 72.0))
                            warnings.append(f"Page {page_num} render DPI clamped to {used_dpi} for memory safety")
                        else:
                            used_dpi = render_dpi
                        img_to_pdf = compute_image_to_pdf_matrix(cb, rot, scale)  # type: ignore[arg-type]

                        bitmap = page.render(scale=scale)
                        try:
                            pil_img = bitmap.to_pil()
                            buf = io.BytesIO()
                            pil_img.save(buf, format="PNG")
                            ocr_res = ocr_engine.recognize_image(buf.getvalue())
                        finally:
                            bitmap.close()

                        ocr_model_version = ocr_res.model_version
                        if ocr_res.warnings:
                            warnings.extend(f"Page {page_num} OCR: {w_msg}" for w_msg in ocr_res.warnings)

                        for o_idx, box in enumerate(ocr_res.boxes):
                            if not box.text.strip():
                                continue
                            pdf_poly = [apply_affine(img_to_pdf, px, py) for px, py in box.polygon_px]
                            xs = [pt[0] for pt in pdf_poly]
                            ys = [pt[1] for pt in pdf_poly]
                            bbox = _clamp_bbox(min(xs), min(ys), max(xs), max(ys), w, h)
                            needs_review = box.confidence < _OCR_VISUAL_REVIEW_CONFIDENCE
                            region = PdfCoordinateRegion(
                                bbox=bbox,
                                polygon=pdf_poly,
                                source_type="ocr",
                                ocr_confidence=round(box.confidence, 4),
                                needs_visual_review=needs_review,
                            )
                            prov = PdfProvenance(
                                page=page_num,
                                crop_box=cb,  # type: ignore[arg-type]
                                media_box=mb,  # type: ignore[arg-type]
                                rotation_deg=rot,  # type: ignore[arg-type]
                                regions=[region],
                                source_type="ocr",
                                ocr_confidence=round(box.confidence, 4),
                                needs_visual_review=needs_review,
                                render_dpi=used_dpi,
                                image_to_pdf_matrix=img_to_pdf,
                            )
                            blocks.append(
                                ParsedBlock(
                                    block_id=f"pdf-p{page_num}-ocr{o_idx}",
                                    node_type="ocr_text",
                                    content=box.text.strip(),
                                    page=page_num,
                                    source_type="ocr",
                                    ocr_confidence=round(box.confidence, 4),
                                    needs_visual_review=needs_review,
                                    provenance=prov.model_dump(),
                                )
                            )
                    elif needs_ocr and (not enable_ocr or ocr_engine is None):
                        ocr_unavailable_pages += 1
                        ocr_state = "OCR disabled" if not enable_ocr else "OCR engine unavailable"
                        warnings.append(f"Page {page_num} requires manual review ({ocr_reason}; {ocr_state})")

                    pages_geo.append(
                        PdfPageGeometry(
                            page=page_num,
                            crop_box=cb,  # type: ignore[arg-type]
                            media_box=mb,  # type: ignore[arg-type]
                            rotation_deg=rot,  # type: ignore[arg-type]
                            render_dpi=used_dpi,
                            image_to_pdf_matrix=img_to_pdf,
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    page_failures += 1
                    warnings.append(f"Page {page_num} parse failure: {type(exc).__name__}: {exc}")
        finally:
            if plumber_doc is not None:
                plumber_doc.close()
    finally:
        pdf_doc.close()

    if page_failures > 0 and page_failures == len(pages_geo) + page_failures:
        status = "failed"
    elif page_failures > 0 or table_failures > 0 or truncated or ocr_unavailable_pages > 0:
        status = "partial"
    else:
        status = "complete"

    return ParsedDocument(
        document_sha256=document_sha256,
        detected_mime="application/pdf",
        parser_name=PARSER_NAME,
        parser_version=PARSER_VERSION,
        ocr_model_version=ocr_model_version,
        parse_status=status,  # type: ignore[arg-type]
        page_count=len(pages_geo),
        pages=pages_geo,
        blocks=blocks,
        tables=tables,
        warnings=warnings,
    )
