"""Deterministic, license-clean PDF (ReportLab BSD + CJK TTF) and safe XLSX (openpyxl) report renderers."""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

PDF_RENDERER_VERSION = "sp-reportlab-cjk-v1"
XLSX_RENDERER_VERSION = "sp-openpyxl-safe-v1"

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_REGISTERED_CJK_FONT: str | None = None
logger = logging.getLogger(__name__)


def _resolve_cjk_font() -> str:
    """Register and return an embedded CJK TrueType font (or CID fallback) once per process."""
    global _REGISTERED_CJK_FONT
    if _REGISTERED_CJK_FONT is not None:
        return _REGISTERED_CJK_FONT

    candidates: list[Path] = []
    env_font = os.environ.get("PDF_CJK_FONT_PATH", "").strip()
    if env_font:
        candidates.append(Path(env_font))

    repo_root = Path(__file__).resolve().parents[3]
    candidates.extend(
        [
            repo_root / "assets" / "fonts" / "NotoSansSC-Regular.ttf",
            Path("/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
            Path(r"C:\Windows\Fonts\simhei.ttf"),
            Path(r"C:\Windows\Fonts\Deng.ttf"),
        ]
    )

    for path in candidates:
        if path.is_file():
            try:
                font_name = "SP_CJK_TTF"
                if path.suffix.lower() == ".ttc":
                    pdfmetrics.registerFont(TTFont(font_name, str(path), subfontIndex=0))
                else:
                    pdfmetrics.registerFont(TTFont(font_name, str(path)))
                _REGISTERED_CJK_FONT = font_name
                return font_name
            except Exception as exc:  # noqa: BLE001
                logger.debug("Skipping candidate CJK font %s: %s", path, exc)
                continue

    # Guaranteed built-in CJK CID fallback (works in any container without external TTF)
    fallback_name = "STSong-Light"
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(fallback_name))
    except Exception:  # noqa: BLE001
        fallback_name = "Helvetica"
    _REGISTERED_CJK_FONT = fallback_name
    return fallback_name


def sanitize_excel_cell(value: Any) -> str:
    """Neutralize Excel formula injection (CSV/XLSX DDE/formula vectors) and return plain string."""
    if value is None:
        return ""
    s = str(value)
    stripped = s.lstrip(" \t\r\n")
    if stripped and (stripped[0] in _FORMULA_PREFIXES or s[0] in _FORMULA_PREFIXES):
        return "'" + s
    return s


def _set_safe_str_cell(ws, row: int, col: int, value: Any):
    cell = ws.cell(row=row, column=col)
    cell.value = sanitize_excel_cell(value)
    cell.data_type = "s"
    return cell


def _xml_escape(text_val: Any) -> str:
    s = str(text_val if text_val is not None else "")
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("\n", "<br/>")
    )


def _verdict_label(verdict: str) -> str:
    return {
        "pass": "通过 (Pass)",
        "fail": "不通过 (Fail)",
        "needs_review": "待人工复核 (Needs Review)",
        "insufficient_evidence": "证据不足 (Insufficient)",
    }.get(str(verdict), str(verdict))


def _tier_label(tier: str) -> str:
    return {
        "low": "低风险 (Low)",
        "medium": "中风险 (Medium)",
        "high": "高风险 (High)",
        "critical": "极高风险 (Critical)",
    }.get(str(tier), str(tier))


def render_audit_report_pdf(
    report_doc: dict[str, Any],
    *,
    project_title: str,
    supplier_name: str,
) -> tuple[bytes, str]:
    """Render an immutable signed audit report JSON into a publication-grade CJK PDF."""
    font_name = _resolve_cjk_font()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"SupplierPilot AI Audit Report - {project_title}",
        author="SupplierPilot AI",
    )

    base = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "SPTitle",
        parent=base["Title"],
        fontName=font_name,
        fontSize=16,
        leading=22,
        textColor=colors.HexColor("#172033"),
        spaceAfter=4,
        alignment=0,
    )
    subtitle_style = ParagraphStyle(
        "SPSubtitle",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#526174"),
        spaceAfter=10,
    )
    h2_style = ParagraphStyle(
        "SPH2",
        parent=base["Heading2"],
        fontName=font_name,
        fontSize=11.5,
        leading=16,
        textColor=colors.HexColor("#2454D6"),
        spaceBefore=10,
        spaceAfter=5,
    )
    body_style = ParagraphStyle(
        "SPBody",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=8.5,
        leading=12.5,
        textColor=colors.HexColor("#1E293B"),
    )
    small_style = ParagraphStyle(
        "SPSmall",
        parent=base["Normal"],
        fontName=font_name,
        fontSize=7.5,
        leading=10.5,
        textColor=colors.HexColor("#475569"),
    )

    story: list[Any] = []
    story.append(Paragraph("SupplierPilot AI · 供应商合规审计正式报告", title_style))
    story.append(
        Paragraph(
            f"审计项目：{_xml_escape(project_title)} &nbsp;|&nbsp; 目标供应商：{_xml_escape(supplier_name)}",
            subtitle_style,
        )
    )

    # Summary metadata table
    meta_rows = [
        [
            Paragraph("<b>报告修订版本</b>", small_style),
            Paragraph(f"Rev.{_xml_escape(report_doc.get('report_revision', 1))}", body_style),
            Paragraph("<b>确定性综合风险分</b>", small_style),
            Paragraph(
                f"{_xml_escape(report_doc.get('overall_score', '0.00'))} ({_xml_escape(_tier_label(str(report_doc.get('risk_tier', 'medium'))))})",
                body_style,
            ),
        ],
        [
            Paragraph("<b>审批决策</b>", small_style),
            Paragraph(_xml_escape(str(report_doc.get("decision", "approve")).upper()), body_style),
            Paragraph("<b>审计任务 ID</b>", small_style),
            Paragraph(_xml_escape(report_doc.get("run_id", "-")), small_style),
        ],
        [
            Paragraph("<b>签批包摘要 (SHA-256)</b>", small_style),
            Paragraph(_xml_escape(report_doc.get("signed_content_digest_sha256", "-")), small_style),
            Paragraph("<b>审批决策 ID</b>", small_style),
            Paragraph(_xml_escape(report_doc.get("approval_decision_id", "-")), small_style),
        ],
    ]
    meta_table = Table(meta_rows, colWidths=[34 * mm, 60 * mm, 32 * mm, 52 * mm])
    meta_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F6F8FB")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(meta_table)

    # Cross-document consistency warnings
    warnings = list(report_doc.get("consistency_warnings") or [])
    if warnings:
        story.append(Paragraph(f"一、跨文档一致性冲突警示 ({len(warnings)} 项)", h2_style))
        for idx, warn in enumerate(warnings, 1):
            w_msg = warn.get("message") if isinstance(warn, dict) else str(warn)
            w_type = warn.get("warning_type", "conflict") if isinstance(warn, dict) else "conflict"
            story.append(
                Paragraph(
                    f"{idx}. [{_xml_escape(w_type)}] {_xml_escape(w_msg)}",
                    body_style,
                )
            )
            story.append(Spacer(1, 2))

    # Findings & citations
    findings = list(report_doc.get("findings") or [])
    story.append(Paragraph(f"二、检查项审计结论与原文引文溯源 ({len(findings)} 项)", h2_style))

    f_rows: list[list[Any]] = [
        [
            Paragraph("<b>编号</b>", small_style),
            Paragraph("<b>检查项与结论</b>", small_style),
            Paragraph("<b>核验状态</b>", small_style),
            Paragraph("<b>审计说明与原文引文</b>", small_style),
        ]
    ]
    for f in findings:
        code = _xml_escape(f.get("checklist_code", "-"))
        title = _xml_escape(f.get("checklist_title") or f.get("title") or "-")
        verdict = _xml_escape(_verdict_label(str(f.get("business_verdict", ""))))
        cit_status = _xml_escape(f.get("citation_status", "-"))
        ret_status = _xml_escape(f.get("retrieval_status", "-"))
        reasoning = _xml_escape(f.get("reasoning") or f.get("summary") or "")

        cite_lines: list[str] = []
        for cit in list(f.get("citations") or [])[:4]:
            page_no = cit.get("page_no")
            excerpt = str(cit.get("server_excerpt") or cit.get("excerpt") or "")[:160]
            doc_vid = str(cit.get("document_version_id") or "")[:8]
            cite_lines.append(
                f"• [版本 {doc_vid} / 第 {page_no or '-'} 页] {_xml_escape(excerpt)}"
            )
        detail_html = reasoning
        if cite_lines:
            detail_html += "<br/><font color='#475569'>" + "<br/>".join(cite_lines) + "</font>"

        f_rows.append(
            [
                Paragraph(code, small_style),
                Paragraph(f"<b>{title}</b><br/>{verdict}", small_style),
                Paragraph(f"检索: {ret_status}<br/>引文: {cit_status}", small_style),
                Paragraph(detail_html or "-", small_style),
            ]
        )

    findings_table = Table(
        f_rows,
        colWidths=[20 * mm, 42 * mm, 28 * mm, 88 * mm],
        repeatRows=1,
    )
    findings_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF0FF")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#172033")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(findings_table)

    story.append(Spacer(1, 8))
    story.append(
        Paragraph(
            f"不可变证据声明：本报告严格基于已签署审批包快照生成（渲染器：{PDF_RENDERER_VERSION}，字体：{font_name}）。任何原文修改或撤权均不影响历史签发哈希可验证性。",
            small_style,
        )
    )

    doc.build(story)
    return buf.getvalue(), PDF_RENDERER_VERSION


def render_audit_report_xlsx(
    report_doc: dict[str, Any],
    *,
    project_title: str,
    supplier_name: str,
) -> tuple[bytes, str]:
    """Render an immutable signed audit report JSON into a formula-injection-safe XLSX workbook."""
    wb = Workbook()

    header_fill = PatternFill(start_color="EAF0FF", end_color="EAF0FF", fill_type="solid")
    header_font = Font(name="Calibri", size=10, bold=True, color="172033")
    body_font = Font(name="Calibri", size=10, color="1E293B")
    wrap_align = Alignment(vertical="top", wrap_text=True)

    # Sheet 1: Summary
    ws_sum = wb.active
    ws_sum.title = "审计总览"
    summary_pairs = [
        ("审计项目", project_title),
        ("目标供应商", supplier_name),
        ("审计任务 ID", report_doc.get("run_id", "")),
        ("报告修订版本", f"Rev.{report_doc.get('report_revision', 1)}"),
        ("审批决策", report_doc.get("decision", "")),
        ("审批决策 ID", report_doc.get("approval_decision_id", "")),
        ("确定性综合风险分", report_doc.get("overall_score", "")),
        ("风险等级", _tier_label(str(report_doc.get("risk_tier", "")))),
        ("签批包摘要 (SHA-256)", report_doc.get("signed_content_digest_sha256", "")),
        ("发现项总数", len(report_doc.get("findings") or [])),
        ("跨文档冲突警示数", len(report_doc.get("consistency_warnings") or [])),
        ("渲染器版本", XLSX_RENDERER_VERSION),
    ]
    _set_safe_str_cell(ws_sum, 1, 1, "指标项").font = header_font
    ws_sum.cell(1, 1).fill = header_fill
    _set_safe_str_cell(ws_sum, 1, 2, "内容").font = header_font
    ws_sum.cell(1, 2).fill = header_fill

    for r_idx, (k, v) in enumerate(summary_pairs, start=2):
        c1 = _set_safe_str_cell(ws_sum, r_idx, 1, k)
        c2 = _set_safe_str_cell(ws_sum, r_idx, 2, v)
        c1.font = Font(name="Calibri", size=10, bold=True, color="334155")
        c2.font = body_font
        c1.alignment = wrap_align
        c2.alignment = wrap_align
    ws_sum.column_dimensions["A"].width = 26
    ws_sum.column_dimensions["B"].width = 72

    # Sheet 2: Findings
    ws_find = wb.create_sheet("检查项发现明细")
    find_headers = [
        "检查项编号",
        "检查项标题",
        "最终结论",
        "检索状态",
        "引文核验状态",
        "证据覆盖",
        "审计说明",
        "建议整改 (CAPA)",
    ]
    for col_idx, h in enumerate(find_headers, start=1):
        c = _set_safe_str_cell(ws_find, 1, col_idx, h)
        c.font = header_font
        c.fill = header_fill

    for row_idx, f in enumerate(report_doc.get("findings") or [], start=2):
        vals = [
            f.get("checklist_code", ""),
            f.get("checklist_title") or f.get("title") or "",
            _verdict_label(str(f.get("business_verdict", ""))),
            f.get("retrieval_status", ""),
            f.get("citation_status", ""),
            f.get("coverage_status", ""),
            f.get("reasoning") or f.get("summary") or "",
            f.get("recommended_capa") or "",
        ]
        for col_idx, val in enumerate(vals, start=1):
            c = _set_safe_str_cell(ws_find, row_idx, col_idx, val)
            c.font = body_font
            c.alignment = wrap_align
    for col_letter, width in (
        ("A", 14),
        ("B", 28),
        ("C", 18),
        ("D", 14),
        ("E", 18),
        ("F", 16),
        ("G", 52),
        ("H", 36),
    ):
        ws_find.column_dimensions[col_letter].width = width

    # Sheet 3: Citations
    ws_cit = wb.create_sheet("原文引文溯源")
    cit_headers = ["检查项编号", "文档版本 ID", "页码", "来源类型", "核验状态", "服务端锁定原文摘录"]
    for col_idx, h in enumerate(cit_headers, start=1):
        c = _set_safe_str_cell(ws_cit, 1, col_idx, h)
        c.font = header_font
        c.fill = header_fill

    cit_row = 2
    for f in report_doc.get("findings") or []:
        code = f.get("checklist_code", "")
        for cit in f.get("citations") or []:
            vals = [
                code,
                cit.get("document_version_id", ""),
                cit.get("page_no", ""),
                cit.get("provenance_type") or cit.get("source_type") or "",
                cit.get("verification_status") or "",
                cit.get("server_excerpt") or cit.get("excerpt") or "",
            ]
            for col_idx, val in enumerate(vals, start=1):
                c = _set_safe_str_cell(ws_cit, cit_row, col_idx, val)
                c.font = body_font
                c.alignment = wrap_align
            cit_row += 1

    for col_letter, width in (("A", 14), ("B", 38), ("C", 10), ("D", 18), ("E", 18), ("F", 68)):
        ws_cit.column_dimensions[col_letter].width = width

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue(), XLSX_RENDERER_VERSION
