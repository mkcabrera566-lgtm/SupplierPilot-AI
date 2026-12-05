#!/usr/bin/env python3
"""Authenticated backup encryption helper (AES-256-GCM + PBKDF2-HMAC-SHA256) for SupplierPilot AI.

Format (SPBK1):
    5B magic ("SPBK1") + 4B big-endian PBKDF2 iterations + 16B salt + 12B nonce + AES-256-GCM ciphertext+tag
    AAD = 37-byte header (magic || iterations || salt || nonce)

Passphrase is read from BACKUP_PASSPHRASE_FILE (preferred) or BACKUP_PASSPHRASE env var.
"""

from __future__ import annotations

import os
import secrets
import struct
import sys
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

MAGIC = b"SPBK1"
HEADER_STRUCT = struct.Struct(">5sI16s12s")
DEFAULT_ITERATIONS = 600_000
MIN_ITERATIONS = 100_000
MAX_ITERATIONS = 5_000_000


def _read_passphrase() -> bytes:
    file_path = os.environ.get("BACKUP_PASSPHRASE_FILE", "").strip()
    if file_path:
        raw = Path(file_path).read_text(encoding="utf-8").strip()
    else:
        raw = os.environ.get("BACKUP_PASSPHRASE", "").strip()
    if not raw:
        raise SystemExit("ERROR: Set BACKUP_PASSPHRASE_FILE or BACKUP_PASSPHRASE for backup crypto.")
    return raw.encode("utf-8")


def _derive_key(passphrase: bytes, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase)


def encrypt_file(src: Path, dst: Path) -> None:
    passphrase = _read_passphrase()
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    iterations = int(os.environ.get("BACKUP_KDF_ITERATIONS", str(DEFAULT_ITERATIONS)))
    if not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
        raise SystemExit(f"ERROR: BACKUP_KDF_ITERATIONS must be between {MIN_ITERATIONS} and {MAX_ITERATIONS}")
    key = _derive_key(passphrase, salt, iterations)
    header = HEADER_STRUCT.pack(MAGIC, iterations, salt, nonce)
    plaintext = src.read_bytes()
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, header)
    tmp_dst = dst.with_suffix(dst.suffix + ".tmp")
    tmp_dst.write_bytes(header + ciphertext)
    tmp_dst.replace(dst)


def decrypt_file(src: Path, dst: Path) -> None:
    passphrase = _read_passphrase()
    blob = src.read_bytes()
    if len(blob) < HEADER_STRUCT.size + 16:
        raise SystemExit("ERROR: Encrypted backup file is truncated or invalid.")
    header = blob[: HEADER_STRUCT.size]
    magic, iterations, salt, nonce = HEADER_STRUCT.unpack(header)
    if magic != MAGIC:
        raise SystemExit("ERROR: Unsupported backup format (unauthenticated CBC archives are rejected).")
    if not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
        raise SystemExit(f"ERROR: Invalid KDF iteration count: {iterations}")
    key = _derive_key(passphrase, salt, iterations)
    try:
        plaintext = AESGCM(key).decrypt(nonce, blob[HEADER_STRUCT.size :], header)
    except InvalidTag as exc:
        raise SystemExit("ERROR: Backup AEAD authentication failed (wrong passphrase or tampered archive).") from exc
    tmp_dst = dst.with_suffix(dst.suffix + ".tmp")
    tmp_dst.write_bytes(plaintext)
    tmp_dst.replace(dst)


def main(argv: list[str]) -> int:
    if len(argv) != 4 or argv[1] not in ("encrypt", "decrypt"):
        print("Usage: backup_crypto.py <encrypt|decrypt> <input_path> <output_path>", file=sys.stderr)
        return 2
    mode, src, dst = argv[1], Path(argv[2]), Path(argv[3])
    if not src.is_file():
        print(f"ERROR: Input file not found: {src}", file=sys.stderr)
        return 1
    if mode == "encrypt":
        encrypt_file(src, dst)
    else:
        decrypt_file(src, dst)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
