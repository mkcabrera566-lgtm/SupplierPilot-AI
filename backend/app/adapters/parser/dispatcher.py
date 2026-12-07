"""Unified DocumentParserPort dispatcher across PDF, DOCX, XLSX, and legacy XLS (ADR-005)."""

from __future__ import annotations

from pathlib import Path

from app.adapters.parser.docx_parser import parse_docx
from app.adapters.parser.pdf_parser import parse_pdf
from app.adapters.parser.rapidocr_adapter import OfflineRapidOCRAdapter
from app.adapters.parser.xlsx_parser import parse_xls_legacy, parse_xlsx
from app.modules.documents.ports.parser import OCRPort, ParsedDocument


class DefaultDocumentParser:
    def __init__(self, ocr_engine: OCRPort | None = None) -> None:
        self._ocr_engine = ocr_engine

    def _resolve_ocr(self) -> OCRPort:
        if self._ocr_engine is None:
            self._ocr_engine = OfflineRapidOCRAdapter()
        return self._ocr_engine

    def parse(
        self,
        file_path: Path,
        *,
        detected_mime: str,
        document_sha256: str,
        enable_ocr: bool = False,
    ) -> ParsedDocument:
        mime = (detected_mime or "").lower().strip()
        if mime == "application/pdf":
            ocr = self._resolve_ocr() if enable_ocr else None
            return parse_pdf(
                file_path,
                document_sha256=document_sha256,
                ocr_engine=ocr,
                enable_ocr=enable_ocr,
            )
        if mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            return parse_docx(file_path, document_sha256=document_sha256)
        if mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            return parse_xlsx(file_path, document_sha256=document_sha256)
        if mime == "application/vnd.ms-excel":
            return parse_xls_legacy(file_path, document_sha256=document_sha256)
        raise ValueError(f"Unsupported MIME type for parser: {detected_mime}")
