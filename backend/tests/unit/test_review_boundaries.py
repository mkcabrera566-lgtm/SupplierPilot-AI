from hashlib import sha256

import pytest
from docx import Document
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from openpyxl import Workbook

from app.adapters.parser.docx_parser import parse_docx
from app.adapters.parser.xlsx_parser import parse_xlsx
from app.core.certificate_conflicts import certificate_expiry_conflicts, certificate_facts
from app.modules.audits.workflow.audit_graph_v1 import AuditGraphCallbacks, build_audit_graph_v1


@pytest.mark.parametrize(
    "change",
    [
        {"decision": "unknown"},
        {"decision_id": ""},
        {"gate_revision": 1},
        {"approval_request_id": None},
        {},
    ],
)
def test_interrupt_replays_only_the_gate(change):
    prepared, issued = [], []

    def prepare(state):
        prepared.append(state["run_id"])
        return {"gate_revision": 2, "approval_request_id": "a", "content_digest_hex": "digest"}

    def finalize(state, decision):
        issued.append(decision)
        return {"final_status": "completed"}

    callbacks = AuditGraphCallbacks(*([lambda state: {}] * 4), prepare, finalize)
    graph = build_audit_graph_v1(callbacks, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "review"}}
    graph.invoke({"run_id": "r"}, config)
    assert graph.get_state(config).next == ("hitl_approval_gate",)
    assert not issued
    payload = {
        "decision": "approve",
        "decision_id": "d",
        "approval_request_id": "b",
        "gate_revision": 3,
        **change,
    }
    if change:
        with pytest.raises(ValueError, match="stale approval"):
            graph.invoke(Command(resume=payload), config)
        assert not issued
    else:
        graph.invoke(Command(resume=payload), config)
        assert issued == [
            {
                "decision": "approve",
                "decision_id": "d",
                "approved_gate_revision": 3,
                "approved_request_id": "b",
            }
        ]
    assert prepared == ["r"]


def test_word_text_and_table_are_not_duplicated(tmp_path):
    doc = Document()
    doc.add_paragraph("合同").add_run("期限")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "三年"
    path = tmp_path / "test.docx"
    doc.save(path)
    parsed = parse_docx(path, document_sha256=sha256(path.read_bytes()).hexdigest())
    assert parsed.blocks[0].content == "合同期限"
    assert parsed.tables[0].cells[0].text == "三年"


def test_sparse_rows_and_delimiters(tmp_path):
    wb = Workbook()
    sheet = wb.active
    sheet.append(["备注", "证书编号", "到期日"])
    sheet["A8"] = "说明 | B8=ABC-123 | C8=2028-01-01\nB9=DEF-123 | C9=2028-01-01"
    sheet["B10"] = "QMS-123"
    sheet["C10"] = "2028/2/29"
    path = tmp_path / "test.xlsx"
    wb.save(path)
    parsed = parse_xlsx(path, document_sha256=sha256(path.read_bytes()).hexdigest())
    (block,) = parsed.blocks
    assert block.provenance["cell_range"] == "A1:C10"
    chunks = [
        {"document_version_id": "v1", "content": block.content, "provenance_json": block.provenance}
    ]
    docs = {v: {"document_id": "one", "original_filename": path.name} for v in ("v1", "v2")}
    facts = certificate_facts(chunks, docs)
    assert list(facts) == ["QMS-123"]
    assert facts["QMS-123"][0]["expiry_date"] == "2028-02-29"
    chunks.append(
        {**chunks[0], "document_version_id": "v2", "content": block.content.replace("2028", "2032")}
    )
    assert certificate_expiry_conflicts(chunks, docs) == []
