"""Document parsing & OCR ports + CanonicalProvenance v1 contract (ADR-005, ADR-011)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field, field_validator


class PdfCoordinateRegion(BaseModel):
    """PDF coordinate region in CanonicalProvenance v1.

    Contract:
    - coord_unit = 'pdf_points' (1/72 inch)
    - coord_origin = 'bottom_left' relative to reference_box ('crop_box')
    - bbox = [x0, y0, x1, y1] with x0 <= x1 and y0 <= y1
    - polygon = optional list of [x, y] points for skewed OCR regions
    """

    bbox: tuple[float, float, float, float]
    polygon: list[tuple[float, float]] | None = None
    source_type: Literal["native_text", "ocr", "table_cell"] = "native_text"
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    needs_visual_review: bool = False

    @field_validator("bbox")
    @classmethod
    def validate_bbox(cls, v: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        x0, y0, x1, y1 = v
        if x1 < x0 or y1 < y0:
            raise ValueError(f"Invalid bbox ordering: {v}")
        return (round(float(x0), 2), round(float(y0), 2), round(float(x1), 2), round(float(y1), 2))


class PdfPageGeometry(BaseModel):
    page: int = Field(ge=1)
    coord_unit: Literal["pdf_points"] = "pdf_points"
    coord_origin: Literal["bottom_left"] = "bottom_left"
    reference_box: Literal["crop_box"] = "crop_box"
    crop_box: tuple[float, float, float, float]
    media_box: tuple[float, float, float, float]
    rotation_deg: Literal[0, 90, 180, 270] = 0
    render_dpi: int | None = None
    image_to_pdf_matrix: list[float] | None = None


class PdfProvenance(BaseModel):
    contract_version: Literal["1.0"] = "1.0"
    locator_kind: Literal["pdf_regions"] = "pdf_regions"
    precise_locatable: bool = True
    page: int = Field(ge=1)
    coord_unit: Literal["pdf_points"] = "pdf_points"
    coord_origin: Literal["bottom_left"] = "bottom_left"
    reference_box: Literal["crop_box"] = "crop_box"
    crop_box: tuple[float, float, float, float]
    media_box: tuple[float, float, float, float]
    rotation_deg: Literal[0, 90, 180, 270] = 0
    regions: list[PdfCoordinateRegion] = Field(default_factory=list)
    source_type: Literal["native_text", "ocr", "table_cell"] = "native_text"
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    needs_visual_review: bool = False
    render_dpi: int | None = None
    image_to_pdf_matrix: list[float] | None = None


class ExcelCellProvenance(BaseModel):
    contract_version: Literal["1.0"] = "1.0"
    locator_kind: Literal["excel_cell"] = "excel_cell"
    precise_locatable: bool = True
    sheet_name: str
    sheet_index: int = Field(ge=0)
    cell_ref: str
    row: int = Field(ge=1)
    col: int = Field(ge=1)
    merge_span: str | None = None
    merge_anchor_ref: str | None = None
    raw_anchor_value: str | None = None
    derived_display_value: str | None = None
    formula_expr: str | None = None
    cached_value: str | None = None
    cache_status: Literal["not_formula", "present_unverified", "missing", "error"] = "not_formula"
    derived_from_conversion: bool = False


class DocxProvenance(BaseModel):
    contract_version: Literal["1.0"] = "1.0"
    locator_kind: Literal["docx_structure"] = "docx_structure"
    precise_locatable: bool = True
    part: Literal["body", "header", "footer"] = "body"
    structure_path: str
    paragraph_index: int | None = None
    table_index: int | None = None
    row: int | None = None
    col: int | None = None
    row_span: int | None = None
    col_span: int | None = None
    page_number_guaranteed: Literal[False] = False


class ParsedTableCell(BaseModel):
    row: int = Field(ge=0)
    col: int = Field(ge=0)
    row_span: int = Field(default=1, ge=1)
    col_span: int = Field(default=1, ge=1)
    text: str
    source_regions: list[PdfCoordinateRegion] = Field(default_factory=list)
    extraction_method: Literal["pdfplumber", "openpyxl", "xlrd", "python_docx", "ocr"]
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    formula_expr: str | None = None
    cached_value: str | None = None
    cache_status: Literal["not_formula", "present_unverified", "missing", "error"] = "not_formula"
    raw_anchor_value: str | None = None
    merge_span: str | None = None


class ParsedTable(BaseModel):
    table_id: str
    title: str | None = None
    page: int | None = None
    sheet_name: str | None = None
    headers: list[str] = Field(default_factory=list)
    cells: list[ParsedTableCell] = Field(default_factory=list)
    row_count: int = 0
    col_count: int = 0
    provenance: dict = Field(default_factory=dict)
    markdown_preview: str = ""


class ParsedBlock(BaseModel):
    block_id: str
    node_type: Literal["heading", "paragraph", "table", "ocr_text", "excel_sheet", "unparsed"]
    content: str
    parent_block_id: str | None = None
    page: int | None = None
    sheet_name: str | None = None
    source_type: Literal["native_text", "ocr", "table_cell", "spreadsheet", "docx"] = "native_text"
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    needs_visual_review: bool = False
    provenance: dict = Field(default_factory=dict)


class ParsedDocument(BaseModel):
    contract_version: Literal["1.0"] = "1.0"
    document_sha256: str
    detected_mime: str
    parser_name: str
    parser_version: str
    ocr_model_version: str | None = None
    parse_status: Literal["complete", "partial", "failed"] = "complete"
    page_count: int = 0
    pages: list[PdfPageGeometry] = Field(default_factory=list)
    blocks: list[ParsedBlock] = Field(default_factory=list)
    tables: list[ParsedTable] = Field(default_factory=list)
    unparsed_elements: list[dict] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PageOcrBox(BaseModel):
    text: str
    confidence: float = Field(ge=0.0, le=1.0)
    polygon_px: list[tuple[float, float]]


class PageOcrResult(BaseModel):
    model_version: str
    boxes: list[PageOcrBox] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class OCRPort(Protocol):
    @property
    def model_version(self) -> str: ...

    def verify_offline_assets(self) -> dict[str, str]: ...

    def recognize_image(self, image_bytes: bytes) -> PageOcrResult: ...


class DocumentParserPort(Protocol):
    def parse(
        self,
        file_path: Path,
        *,
        detected_mime: str,
        document_sha256: str,
        enable_ocr: bool = False,
    ) -> ParsedDocument: ...
