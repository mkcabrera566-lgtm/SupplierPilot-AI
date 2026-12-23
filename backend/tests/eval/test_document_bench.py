"""Deterministic synthetic certificates. See bench/README.md for reproduction."""

import hashlib
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from openpyxl import Workbook
from reportlab.pdfgen.canvas import Canvas

from app.adapters.parser.docx_parser import parse_docx
from app.adapters.parser.pdf_parser import parse_pdf
from app.adapters.parser.xlsx_parser import parse_xlsx
from app.core.certificate_conflicts import certificate_expiry_conflicts, certificate_facts
from app.modules.rag.chunker import build_chunks_from_blocks

ROOT = Path(__file__).resolve().parents[3]
SCENARIOS = (
    "ledger_differs",
    "letter_differs",
    "same",
    "different_id",
    "all_different",
    "invalid_date",
    "alternate_label",
    "split_paragraph",
)
PARSERS = {"pdf": parse_pdf, "xlsx": parse_xlsx, "docx": parse_docx}


def generate(folder, i, scenario):
    cid = f"QMS-{8812 + i}"
    day = 1 + i % 20
    base, early, late = [date(y, 3, day) for y in (2027, 2026, 2028)]
    ledger_id = f"ALT-{i + 100}" if scenario == "different_id" else cid
    ledger = early if scenario in ("ledger_differs", "different_id", "all_different") else base
    letter = (
        late
        if scenario in ("letter_differs", "all_different", "alternate_label", "split_paragraph")
        else base
    )
    pdf = Canvas(str(folder / "QMS.pdf"), invariant=True)
    for n, line in enumerate(
        [
            "QUALITY MANAGEMENT SYSTEM",
            f"Certificate No: {cid}",
            "Issued: 2025-03-01",
            f"Valid until: {base}",
        ]
    ):
        pdf.drawString(70, 760 - n * 22, line)
    pdf.save()
    wb = Workbook()
    sheet = wb.active
    sheet.title = "资质台账"
    sheet.append(["类别", "证书编号", "到期日"])
    row = 5 + i % 4
    sheet[f"A{row}"] = "ISO 9001"
    sheet[f"B{row}"] = ledger_id
    sheet[f"C{row}"] = ledger if i % 2 == 0 else ledger.strftime("%Y/%m/%d")
    wb.save(folder / "Register.xlsx")
    doc = Document()
    doc.add_heading("供应商资质确认函", 1)
    prefix = f"证书编号：{cid}，"
    label = "证照终止时间" if scenario == "alternate_label" else "有效期至"
    value = "2027-02-30" if scenario == "invalid_date" else f"{letter.year}年3月{day}日"
    if scenario == "split_paragraph":
        doc.add_paragraph(prefix)
        prefix = ""
    doc.add_paragraph(f"{prefix}{label}：{value}。")
    doc.save(folder / "Letter.docx")
    expected = {
        "pdf": [cid, str(base)],
        "xlsx": [ledger_id, str(ledger)],
        "docx": None if scenario == "invalid_date" else [cid, str(letter)],
    }
    return expected, row


def evaluate(folder):
    cases, demo, scores = [], [], Counter(FP=0, FN=0, TP=0, TN=0, invalid_accepted=0)
    for i in range(3 * len(SCENARIOS)):
        scenario = SCENARIOS[i % len(SCENARIOS)]
        expected, row = generate(folder, i, scenario)
        chunks, docs, excerpts = [], {}, {}
        for path in sorted(folder.iterdir()):
            ext = path.suffix[1:]
            docs[ext] = {"document_id": ext, "original_filename": path.name}
            parsed = PARSERS[ext](
                path, document_sha256=hashlib.sha256(path.read_bytes()).hexdigest()
            )
            assert parsed.parse_status == "complete"
            prepared = build_chunks_from_blocks([b.model_dump() for b in parsed.blocks])
            chunks.extend(
                {"document_version_id": ext, "provenance_json": c.provenance, "content": c.content}
                for c in prepared
            )
            excerpts[ext] = "\n".join(c.content for c in prepared)
        facts = certificate_facts(chunks, docs)
        actual, positions = {}, {}
        for cid, sources in facts.items():
            for source in sources:
                ext = source["document_version_id"]
                assert ext not in actual
                actual[ext] = [cid, source["expiry_date"]]
                anchor = source.get("anchor", {})
                positions[ext] = {
                    "pdf": anchor.get("page"),
                    "docx": anchor.get("structure_path"),
                    "xlsx": source.get("cell"),
                }[ext]
        for ext, truth in expected.items():
            if truth:
                scores[ext + "_total"] += 1
                scores[ext + "_correct"] += int(actual.get(ext) == truth)
            elif ext in actual:
                scores["invalid_accepted"] += 1
        expected_positions = {"pdf": 1, "docx": "body.p[1]", "xlsx": f"C{row}"}
        scores["located"] += sum(v == expected_positions[k] for k, v in positions.items())
        scores["extracted"] += len(actual)
        truth = scenario in (
            "ledger_differs",
            "letter_differs",
            "all_different",
            "alternate_label",
            "split_paragraph",
        )
        alerts = certificate_expiry_conflicts(chunks, docs)
        predicted = [a["certificate_id"] for a in alerts]
        assert not predicted or predicted == [expected["pdf"][0]]
        scores[
            {(True, True): "TP", (False, True): "FP", (False, False): "TN", (True, False): "FN"}[
                truth, bool(predicted)
            ]
        ] += 1
        cases.append(
            {
                "case": i,
                "scenario": scenario,
                "expected": expected,
                "actual": actual,
                "locations": positions,
                "conflict": truth,
                "detected": predicted,
            }
        )
        if i in (0, 1, 2, 7):
            demo.append(
                {"fields": actual, "locations": positions, "text": excerpts, "conflicts": predicted}
            )
    return {
        ROOT / "bench/results.json": json.dumps({"scores": dict(scores), "cases": cases}, indent=2)
        + "\n",
        ROOT / "demo/cases.js": "const samples = "
        + json.dumps(demo, ensure_ascii=False, indent=2)
        + ";\n",
    }


def test_document_benchmark(tmp_path):
    for path, result in evaluate(tmp_path).items():
        assert result == path.read_text(encoding="utf8"), path


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        raise SystemExit("Run with --write to regenerate synthetic snapshots")
    with TemporaryDirectory() as tmp:
        for path, result in evaluate(Path(tmp)).items():
            path.write_text(result, encoding="utf8", newline="\n")
