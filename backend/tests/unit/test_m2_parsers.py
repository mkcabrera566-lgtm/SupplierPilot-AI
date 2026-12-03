"""M2.1 & M2.2 parser golden tests: zero AGPL SBOM, PDF geometry/rotations, offline RapidOCR,
two-stage Excel merges & missing formula cache, DOCX structure, and sandbox containment (ADR-005).
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import zipfile
from pathlib import Path

import openpyxl
import pytest
from docx import Document
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app.adapters.parser.docx_parser import parse_docx
from app.adapters.parser.pdf_parser import parse_pdf
from app.adapters.parser.rapidocr_adapter import (
    OfflineOCRAssetError,
    OfflineRapidOCRAdapter,
)
from app.adapters.parser.subprocess_runner import (
    _build_scrubbed_env,
    run_parse_in_sandbox,
)
from app.adapters.parser.xlsx_parser import parse_xlsx


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_sbom_zero_agpl_pymupdf():
    """ADR-005 hard gate: zero unauthorized PyMuPDF / fitz / mupdf packages installed."""
    installed = {dist.metadata["Name"].lower() for dist in importlib.metadata.distributions() if dist.metadata["Name"]}
    forbidden = {"pymupdf", "pymupdfb", "fitz", "mupdf"}
    assert installed.isdisjoint(forbidden), f"Forbidden AGPL packages found: {installed & forbidden}"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pdf_parser_rotations_and_canonical_provenance(tmp_path: Path, rotation: int):
    pdf_path = tmp_path / f"rot_{rotation}.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=(400, 600))
    c.setPageRotation(rotation)
    c.drawString(50, 280, "ISO 9001:2015 Certificate No. CERT-2026-8899")
    c.drawString(50, 250, "Valid until 2027-12-31 for Supplier Alpha Corp")
    c.showPage()
    c.save()

    parsed = parse_pdf(pdf_path, document_sha256=_sha(pdf_path), enable_ocr=False)
    assert parsed.parse_status == "complete"
    assert parsed.page_count == 1
    assert parsed.pages[0].rotation_deg == rotation
    assert parsed.pages[0].coord_unit == "pdf_points"
    assert parsed.pages[0].coord_origin == "bottom_left"
    assert parsed.pages[0].reference_box == "crop_box"

    native_blocks = [b for b in parsed.blocks if b.source_type == "native_text"]
    assert native_blocks, "Expected native text blocks"
    combined = " ".join(b.content for b in native_blocks)
    assert "CERT-2026-8899" in combined
    prov = native_blocks[0].provenance
    assert prov["contract_version"] == "1.0"
    assert prov["rotation_deg"] == rotation
    assert len(prov["regions"]) == 1
    x0, y0, x1, y1 = prov["regions"][0]["bbox"]
    assert x1 > x0 and y1 > y0


def test_offline_rapidocr_integrity_and_scanned_pdf(tmp_path: Path):
    """Verify offline RapidOCR SHA-256 checks (fail on tamper) and real image-only PDF OCR."""
    ocr = OfflineRapidOCRAdapter()
    verified = ocr.verify_offline_assets()
    assert len(verified) == 3

    # Tampered/missing model directory must fail loudly without attempting network download
    bad_ocr = OfflineRapidOCRAdapter(models_dir=tmp_path / "missing_models")
    with pytest.raises(OfflineOCRAssetError):
        bad_ocr.verify_offline_assets()

    # Create a real raster-only scanned PDF containing crisp high-contrast English text
    img = Image.new("RGB", (900, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((40, 80), "ISO 14001 AUDIT CERTIFICATE 2026", fill=(0, 0, 0))
    draw.text((40, 140), "SUPPLIER CODE SUP-9901 PASSED", fill=(0, 0, 0))
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")
    img_buf.seek(0)

    scanned_pdf = tmp_path / "scanned.pdf"
    c = canvas.Canvas(str(scanned_pdf), pagesize=(500, 300))
    c.drawImage(ImageReader(img_buf), 20, 60, width=460, height=180)
    c.showPage()
    c.save()

    parsed = parse_pdf(scanned_pdf, document_sha256=_sha(scanned_pdf), ocr_engine=ocr, enable_ocr=True)
    assert parsed.parse_status == "complete"
    assert parsed.ocr_model_version == ocr.model_version
    ocr_blocks = [b for b in parsed.blocks if b.source_type == "ocr"]
    assert ocr_blocks, "Expected OCR text blocks on image-only PDF"
    joined = " ".join(b.content for b in ocr_blocks).upper()
    assert "ISO" in joined or "AUDIT" in joined or "SUP" in joined
    # Verify OCR bbox was inverse-transformed into crop_box-relative pdf_points
    prov = ocr_blocks[0].provenance
    assert prov["coord_unit"] == "pdf_points"
    assert prov["image_to_pdf_matrix"] is not None
    x0, y0, x1, y1 = prov["regions"][0]["bbox"]
    assert 0 <= x0 < x1 <= 500
    assert 0 <= y0 < y1 <= 300


def test_excel_two_stage_merges_and_missing_formula_cache(tmp_path: Path):
    """ADR-005 golden set: merged anchor preservation + missing formula cache NEVER coerced to 0."""
    xlsx_path = tmp_path / "audit_sheet.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "QualityMetrics"
    ws["A1"] = "Inspection Category"
    ws["B1"] = "Value"
    ws["A2"] = "Defect Rate"
    ws.merge_cells("A2:A3")
    ws["B2"] = 10
    ws["B3"] = 20
    # Formula written by openpyxl has NO cached value -> must be cache_status='missing', cached_value=None
    ws["A4"] = "Total"
    ws["B4"] = "=SUM(B2:B3)"
    wb.save(xlsx_path)

    # Also test a formula with cached error (#DIV/0!) by injecting <v>#DIV/0!</v> in a second workbook
    parsed = parse_xlsx(xlsx_path, document_sha256=_sha(xlsx_path))
    assert parsed.parse_status == "complete"
    assert len(parsed.tables) == 1
    table = parsed.tables[0]
    assert table.sheet_name == "QualityMetrics"

    cells_by_rc = {(c.row, c.col): c for c in table.cells}
    # Anchor cell A2 (row=1, col=0) has row_span=2 and merge_span='A2:A3'
    assert cells_by_rc[(1, 0)].row_span == 2
    assert cells_by_rc[(1, 0)].merge_span == "A2:A3"
    assert cells_by_rc[(1, 0)].raw_anchor_value == "Defect Rate"
    # Covered cell A3 (row=2, col=0) preserves merge_span & raw_anchor_value
    assert cells_by_rc[(2, 0)].merge_span == "A2:A3"
    assert cells_by_rc[(2, 0)].raw_anchor_value == "Defect Rate"

    # Formula cell B4 (row=3, col=1) has missing cache: MUST be 'missing' and NEVER '0' or ''
    b4 = cells_by_rc[(3, 1)]
    assert b4.formula_expr == "=SUM(B2:B3)"
    assert b4.cache_status == "missing"
    assert b4.cached_value is None
    assert b4.text != "0" and b4.text != ""

    # Inject cached error (#DIV/0!) and cached value (30) into XML to verify all 3 cache_status modes
    import re

    err_xlsx = tmp_path / "err_sheet.xlsx"
    with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(err_xlsx, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml_str = re.sub(
                    r'<c r="B4"[^>]*>.*?</c>',
                    '<c r="B4" t="e"><f>SUM(B2:B3)</f><v>#DIV/0!</v></c>',
                    data.decode("utf-8"),
                )
                data = xml_str.encode("utf-8")
            zout.writestr(item, data)
    parsed_err = parse_xlsx(err_xlsx, document_sha256=_sha(err_xlsx))
    err_cells = {(c.row, c.col): c for c in parsed_err.tables[0].cells}
    assert err_cells[(3, 1)].cache_status == "error"
    assert err_cells[(3, 1)].cached_value == "#DIV/0!"

    cached_xlsx = tmp_path / "cached_sheet.xlsx"
    with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(cached_xlsx, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml_str = re.sub(
                    r'<c r="B4"[^>]*>.*?</c>',
                    '<c r="B4"><f>SUM(B2:B3)</f><v>30</v></c>',
                    data.decode("utf-8"),
                )
                data = xml_str.encode("utf-8")
            zout.writestr(item, data)
    parsed_cached = parse_xlsx(cached_xlsx, document_sha256=_sha(cached_xlsx))
    cached_cells = {(c.row, c.col): c for c in parsed_cached.tables[0].cells}
    assert cached_cells[(3, 1)].cache_status == "present_unverified"
    assert cached_cells[(3, 1)].cached_value == "30"


def test_docx_parser_structure_and_merges(tmp_path: Path):
    docx_path = tmp_path / "supplier_policy.docx"
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "CONFIDENTIAL SUPPLIER SOP-2026"
    doc.add_heading("1. Quality Control Policy", level=1)
    doc.add_paragraph("All batches must comply with ISO 9001:2015 Section 8.5.")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Metric"
    tbl.cell(0, 1).text = "Target"
    tbl.cell(1, 0).merge(tbl.cell(1, 1))
    tbl.cell(1, 0).text = "Merged full-width row"
    doc.save(str(docx_path))

    parsed = parse_docx(docx_path, document_sha256=_sha(docx_path))
    assert parsed.parse_status == "complete"
    assert parsed.page_count == 0  # DOCX does not promise fixed pages
    assert any(b.provenance.get("part") == "header" for b in parsed.blocks)
    assert any(b.node_type == "heading" and "Quality Control" in b.content for b in parsed.blocks)
    assert len(parsed.tables) == 1
    assert any(c.col_span == 2 for c in parsed.tables[0].cells)
    assert all(b.provenance.get("page_number_guaranteed") is False for b in parsed.blocks)


def test_subprocess_sandbox_scrubs_secrets_and_parses(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "super-secret-jwt-do-not-leak")
    monkeypatch.setenv("SP_APP_PASSWORD", "super-secret-db-pass")
    scrubbed = _build_scrubbed_env(tmp_path, max_memory_mb=512)
    assert "JWT_SECRET" not in scrubbed
    assert "SP_APP_PASSWORD" not in scrubbed
    assert scrubbed["HTTP_PROXY"] == ""

    pdf_path = tmp_path / "sandbox_ok.pdf"
    c = canvas.Canvas(str(pdf_path), pagesize=(400, 400))
    c.drawString(40, 300, "Sandboxed PDF content CERT-SAND-01")
    c.showPage()
    c.save()

    parsed = run_parse_in_sandbox(
        pdf_path,
        detected_mime="application/pdf",
        document_sha256=_sha(pdf_path),
        enable_ocr=False,
        timeout_seconds=30.0,
    )
    assert parsed.parse_status == "complete"
    assert any("CERT-SAND-01" in b.content for b in parsed.blocks)
