"""Exact Origin allowlist and session-bound CSRF validation (ADR-010)."""

from __future__ import annotations

from urllib.parse import urlparse

from fastapi import HTTPException, Request

from app.core.config import Settings


def _canonical_origin(raw: str) -> str | None:
    value = raw.strip()
    if not value or value.lower() == "null":
        return None
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
        return None
    port = parsed.port
    default_port = 80 if parsed.scheme == "http" else 443
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    if port is None or port == default_port:
        return f"{parsed.scheme}://{host}"
    return f"{parsed.scheme}://{host}:{port}"


def verify_exact_origin(request: Request, settings: Settings) -> str:
    raw_origin = request.headers.get("origin")
    if not raw_origin:
        raise HTTPException(status_code=403, detail="Missing Origin header")
    canonical = _canonical_origin(raw_origin)
    allowed = {_canonical_origin(item) for item in settings.allowed_origins_list}
    allowed.discard(None)
    if canonical is None or canonical not in allowed:
        raise HTTPException(status_code=403, detail="Origin is not allowed")
    return canonical


def require_csrf_header(request: Request) -> str:
    token = request.headers.get("x-csrf-token", "").strip()
    if not token:
        raise HTTPException(status_code=403, detail="Missing X-CSRF-Token header")
    return token
