"""Upload MIME, magic-byte, and OOXML ZIP-bomb / XXE security guard (ADR-004, ADR-005)."""

from __future__ import annotations

import zipfile
from pathlib import Path

ALLOWED_EXTENSIONS = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

MAX_OOXML_ENTRIES = 2000
MAX_OOXML_SINGLE_ENTRY_BYTES = 25 * 1024 * 1024
MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_OOXML_COMPRESSION_RATIO = 100.0
MAX_OOXML_PATH_LENGTH = 260


class DocumentValidationError(ValueError):
    pass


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

    # DOCX and XLSX are OOXML ZIP containers.
    if not header.startswith(b"PK\x03\x04"):
        raise DocumentValidationError("File header does not match OOXML ZIP signature")

    _validate_ooxml_archive(file_path, ext)
    return ALLOWED_EXTENSIONS[ext]


def _validate_ooxml_archive(file_path: Path, ext: str) -> None:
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

            entry_bytes = 0
            xml_sniff = b""
            with zf.open(info, "r") as member:
                while True:
                    chunk = member.read(65536)
                    if not chunk:
                        break
                    if len(xml_sniff) < 4096:
                        xml_sniff += chunk[: 4096 - len(xml_sniff)]
                    entry_bytes += len(chunk)
                    total_uncompressed += len(chunk)
                    if entry_bytes > MAX_OOXML_SINGLE_ENTRY_BYTES:
                        raise DocumentValidationError("OOXML entry exceeds decompression limit")
                    if total_uncompressed > MAX_OOXML_TOTAL_UNCOMPRESSED_BYTES:
                        raise DocumentValidationError("OOXML archive exceeds total decompression limit")
                    if total_uncompressed / compressed_size > MAX_OOXML_COMPRESSION_RATIO:
                        raise DocumentValidationError("OOXML archive compression ratio exceeds safety limit")

            if norm.endswith((".xml", ".rels")):
                upper = xml_sniff.upper()
                if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
                    raise DocumentValidationError("XML DTD/ENTITY declarations are forbidden")

        if "[content_types].xml" not in seen_names:
            raise DocumentValidationError("Missing [Content_Types].xml in OOXML archive")
        if ext == ".docx" and "word/document.xml" not in seen_names:
            raise DocumentValidationError("Invalid DOCX structure (missing word/document.xml)")
        if ext == ".xlsx" and "xl/workbook.xml" not in seen_names:
            raise DocumentValidationError("Invalid XLSX structure (missing xl/workbook.xml)")
