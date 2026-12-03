"""Cryptographic primitives: Argon2id passwords, AES-256-GCM + AAD, HS256 JWT."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_PASSWORD_HASHER = PasswordHasher()
_DUMMY_HASH = _PASSWORD_HASHER.hash("supplierpilot-dummy-password-for-timing-parity")
_ALLOWED_JWT_ALGORITHMS = ("HS256",)
_GCM_MAGIC = b"SPGCM"


def hash_password(password: str) -> str:
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    target = password_hash or _DUMMY_HASH
    try:
        matched = _PASSWORD_HASHER.verify(target, password)
    except (VerifyMismatchError, InvalidHashError):
        return False
    return bool(password_hash and matched)


def sha256_bytes(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def constant_time_equal_bytes(left: bytes, right: bytes) -> bool:
    return hmac.compare_digest(left, right)


def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def encrypt_secret(
    plaintext: str,
    master_key_b64: str,
    aad: str,
    key_version: int = 1,
) -> bytes:
    if not 1 <= key_version <= 65535:
        raise ValueError("key_version must be between 1 and 65535")
    key = base64.b64decode(master_key_b64, validate=True)
    if len(key) != 32:
        raise ValueError("AES-256-GCM master key must be 32 bytes")
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return _GCM_MAGIC + key_version.to_bytes(2, "big") + nonce + ciphertext


def decrypt_secret(blob: bytes, master_key_b64: str, aad: str) -> tuple[str, int]:
    header_len = len(_GCM_MAGIC) + 2 + 12
    if len(blob) < header_len + 16 or not blob.startswith(_GCM_MAGIC):
        raise ValueError("Malformed encrypted secret envelope")
    key_version = int.from_bytes(blob[len(_GCM_MAGIC) : len(_GCM_MAGIC) + 2], "big")
    nonce = blob[len(_GCM_MAGIC) + 2 : header_len]
    ciphertext = blob[header_len:]
    key = base64.b64decode(master_key_b64, validate=True)
    if len(key) != 32:
        raise ValueError("AES-256-GCM master key must be 32 bytes")
    plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad.encode("utf-8"))
    return plaintext.decode("utf-8"), key_version


def create_access_jwt(
    *,
    secret: str,
    issuer: str,
    audience: str,
    user_id: UUID,
    tenant_id: UUID,
    session_family_id: UUID,
    authz_version: int,
    jti: str,
    ttl_minutes: int = 15,
) -> str:
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": str(user_id),
        "tid": str(tenant_id),
        "sid": str(session_family_id),
        "authz_version": authz_version,
        "jti": jti,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl_minutes)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_access_jwt(
    token: str,
    *,
    secret: str,
    issuer: str,
    audience: str,
) -> dict[str, Any]:
    header = jwt.get_unverified_header(token)
    if header.get("alg") not in _ALLOWED_JWT_ALGORITHMS:
        raise jwt.InvalidAlgorithmError("Unsupported JWT algorithm")
    return jwt.decode(
        token,
        secret,
        algorithms=list(_ALLOWED_JWT_ALGORITHMS),
        issuer=issuer,
        audience=audience,
        options={
            "require": [
                "iss",
                "aud",
                "sub",
                "tid",
                "sid",
                "exp",
                "nbf",
                "iat",
                "jti",
                "authz_version",
            ]
        },
    )
