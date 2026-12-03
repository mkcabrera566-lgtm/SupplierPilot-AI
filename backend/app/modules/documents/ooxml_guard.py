"""Upload MIME, magic-byte, and full-stream Expat OOXML ZIP-bomb / XXE guard (ADR-004, ADR-005)."""

from __future__ import annotations

import zipfile
from pathlib import Path
from xml.parsers import expat

ALLOWED_EXTENSIONS = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
}

MAX_OOXML_ENTRIES = 2000
MAX_OOXML_SINGLE_ENTRY_BYTES = 25 * 1024 * 1024
MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_OOXML_COMPRESSION_RATIO = 100.0
MAX_OOXML_PATH_LENGTH = 260


class DocumentValidationError(ValueError):
    pass


def _create_safe_xml_parser() -> expat.XMLParserType:
    parser = expat.ParserCreate()

    def _forbid_dtd(*_args, **_kwargs):
        raise DocumentValidationError("XML DTD/ENTITY declarations are forbidden")

    def _forbid_external(*_args, **_kwargs):
        raise DocumentValidationError("XML external entities are forbidden")

    parser.StartDoctypeDeclHandler = _forbid_dtd
    parser.EntityDeclHandler = _forbid_dtd
    parser.UnparsedEntityDeclHandler = _forbid_dtd
    parser.ExternalEntityRefHandler = _forbid_external
    return parser


def validate_uploaded_file(file_path: Path, original_filename: str) -> str:
    ext = Path(original_filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise DocumentValidationError(f"Unsupported file extension: {ext or 'none'}")

    with file_path.open("rb") as fh:
        header = fh.read(8)

    if ext == ".pdf":
        if not header.startswith(b"%PDF-"):
            raise DocumentValidationError("File header does not match PDF signature")
        return ALLOWED_EXTENSIONS[ext]

    if ext == ".xls":
        if not header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            raise DocumentValidationError("File header does not match legacy XLS OLE2 signature")
        return ALLOWED_EXTENSIONS[ext]

    if not header.startswith(b"PK\x03\x04"):
        raise DocumentValidationError("File header does not match OOXML ZIP signature")

    validate_ooxml_archive(file_path, ext)
    return ALLOWED_EXTENSIONS[ext]


def validate_ooxml_archive(file_path: Path, ext: str) -> None:
    compressed_size = max(file_path.stat().st_size, 1)
    try:
        zf = zipfile.ZipFile(file_path, "r")
    except zipfile.BadZipFile as exc:
        raise DocumentValidationError("Corrupted or invalid OOXML ZIP archive") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_OOXML_ENTRIES:
            raise DocumentValidationError("OOXML archive exceeds maximum entry count")

        seen_names: set[str] = set()
        total_uncompressed = 0
        for info in infos:
            name = info.filename
            if (
                len(name) > MAX_OOXML_PATH_LENGTH
                or name.startswith(("/", "\\"))
                or ".." in name.replace("\\", "/").split("/")
            ):
                raise DocumentValidationError("OOXML archive contains unsafe path entry")
            norm = name.replace("\\", "/").lower()
            if norm in seen_names:
                raise DocumentValidationError("OOXML archive contains duplicate entry")
            seen_names.add(norm)
            if info.flag_bits & 0x1:
                raise DocumentValidationError("Encrypted OOXML files are not supported")
            if norm.endswith(".bin") and "vbaproject" in norm:
                raise DocumentValidationError("Macro-enabled OOXML files are rejected")

            is_xml = norm.endswith((".xml", ".rels"))
            xml_parser = _create_safe_xml_parser() if is_xml else None
            entry_bytes = 0
            with zf.open(info, "r") as member:
                while True:
                    chunk = member.read(65536)
                    if not chunk:
                        break
                    entry_bytes += len(chunk)
                    total_uncompressed += len(chunk)
                    if entry_bytes > MAX_OOXML_SINGLE_ENTRY_BYTES:
                        raise DocumentValidationError("OOXML entry exceeds decompression limit")
                    if total_uncompressed > MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES:
                        raise DocumentValidationError("OOXML archive exceeds total decompression limit")
                    if total_uncompressed / compressed_size > MAX_OOXML_COMPRESSION_RATIO:
                        raise DocumentValidationError(
                            "OOXML archive compression ratio exceeds safety limit"
                        )
                    if xml_parser is not None:
                        try:
                            xml_parser.Parse(chunk, False)
                        except expat.ExpatError as exc:
                            raise DocumentValidationError("Malformed XML inside OOXML archive") from exc
                if xml_parser is not None:
                    try:
                        xml_parser.Parse(b"", True)
                    except expat.ExpatError as exc:
                        raise DocumentValidationError("Malformed XML inside OOXML archive") from exc

        if "[content_types].xml" not in seen_names:
            raise DocumentValidationError("Missing [Content_Types].xml in OOXML archive")
        if ext == ".docx" and "word/document.xml" not in seen_names:
            raise DocumentValidationError("Invalid DOCX structure (missing word/document.xml)")
        if ext == ".xlsx" and "xl/workbook.xml" not in seen_names:
            raise DocumentValidationError("Invalid XLSX structure (missing xl/workbook.xml)")
