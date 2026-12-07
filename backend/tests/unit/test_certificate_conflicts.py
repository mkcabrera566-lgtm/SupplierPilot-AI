from hashlib import sha256
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.adapters.parser.pdf_parser import parse_pdf
from app.adapters.parser.xlsx_parser import parse_xlsx
from app.core.certificate_conflicts import certificate_expiry_conflicts, warning_messages
from app.modules.rag.chunker import build_chunks_from_blocks

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
PDF = EXAMPLES / "01_Apex_ISO9001_Certificate_2026.pdf"
XLSX = EXAMPLES / "02_Apex_Supplier_Qualification_Summary.xlsx"
DOCS = {
    "pdf": {"document_id": "pdf-doc", "original_filename": PDF.name},
    "xlsx": {"document_id": "xlsx-doc", "original_filename": XLSX.name},
}


def _parsed_chunks(path, version, parser):
    parsed = parser(path, document_sha256=sha256(path.read_bytes()).hexdigest())
    assert parsed.parse_status == "complete"
    return [
        {"document_version_id": version, "content": c.content, "provenance_json": c.provenance}
        for c in build_chunks_from_blocks([b.model_dump() for b in parsed.blocks])
    ]


def _pdf_parser(path, **kw):
    return parse_pdf(path, enable_ocr=False, **kw)


def test_real_demo_has_one_conflict_with_both_source_locations():
    pdf = _parsed_chunks(PDF, "pdf", _pdf_parser)
    excel = _parsed_chunks(XLSX, "xlsx", parse_xlsx)
    conflict, = certificate_expiry_conflicts(pdf + excel + excel, DOCS)
    left, right = conflict["evidence"]
    assert conflict["certificate_id"] == "ISO-9001-2026-8812"
    assert left["expiry_date"] == "2027-03-01" and left["anchor"]["page"] == 1
    assert left["anchor"]["regions"]
    assert (right["expiry_date"], right["sheet_name"], right["cell"]) == (
        "2026-03-01", "Qualification Summary", "E5",
    )
    assert warning_messages(["old", conflict]) == ["old", conflict["message"]]


@pytest.mark.parametrize("variation", ["same_date", "different_certificate", "no_workbook"])
def test_certificate_conflict_requires_same_id_with_different_dates_in_two_documents(tmp_path, variation):
    pdf = _parsed_chunks(PDF, "pdf", _pdf_parser)
    if variation == "no_workbook":
        assert certificate_expiry_conflicts(pdf, DOCS) == []
        return
    wb = load_workbook(XLSX)
    sheet = wb["Qualification Summary"]
    if variation == "same_date":
        sheet["E5"] = "2027-03-01"
        sheet["A7"] = sheet["A7"].value.replace("2026-03-01", "2027-03-01")
    else:
        sheet["C5"] = "ISO-9001-2026-9900"
        sheet["A7"] = sheet["A7"].value.replace("ISO-9001-2026-8812", "ISO-9001-2026-9900")
    workbook = tmp_path / "variant.xlsx"
    wb.save(workbook)
    excel = _parsed_chunks(workbook, "xlsx", parse_xlsx)
    assert certificate_expiry_conflicts(pdf + excel, DOCS) == []
