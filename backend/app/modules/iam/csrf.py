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
    """Strict Origin check for all Cookie-authenticated state-changing POST endpoints."""
    raw_origin = request.headers.get("origin")
    if not raw_origin:
        raise HTTPException(status_code=403, detail="Missing Origin header")
    canonical = _canonical_origin(raw_origin)
    allowed = {_canonical_origin(item) for item in settings.allowed_origins_list}
    allowed.discard(None)
    if canonical is None or canonical not in allowed:
        raise HTTPException(status_code=403, detail="Origin is not allowed")
    return canonical


def verify_bootstrap_origin(request: Request, settings: Settings) -> str:
    """Origin check for GET /auth/csrf-bootstrap.

    Browsers omit `Origin` on same-origin GET requests (Vite proxy / Nginx same-origin),
    sending `Sec-Fetch-Site: same-origin` (and optionally `Referer`) instead.
    - If `Origin` is present: enforce exact allowlist match.
    - If `Origin` is absent: require `Sec-Fetch-Site: same-origin`, and if `Referer` is
      present validate its scheme+host+port is in the exact allowlist.
    """
    allowed = {_canonical_origin(item) for item in settings.allowed_origins_list}
    allowed.discard(None)

    raw_origin = request.headers.get("origin")
    if raw_origin is not None:
        canonical = _canonical_origin(raw_origin)
        if canonical is None or canonical not in allowed:
            raise HTTPException(status_code=403, detail="Origin is not allowed")
        return canonical

    sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    if sec_fetch_site != "same-origin":
        raise HTTPException(status_code=403, detail="Missing Origin header")

    raw_referer = request.headers.get("referer")
    if raw_referer:
        parsed = urlparse(raw_referer)
        ref_origin = (
            f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
            if parsed.port
            else f"{parsed.scheme}://{parsed.hostname}"
        )
        canonical_ref = _canonical_origin(ref_origin)
        if canonical_ref is None or canonical_ref not in allowed:
            raise HTTPException(status_code=403, detail="Referer origin is not allowed")
        return canonical_ref

    return "same-origin"


def require_csrf_header(request: Request) -> str:
    token = request.headers.get("x-csrf-token", "").strip()
    if not token:
        raise HTTPException(status_code=403, detail="Missing X-CSRF-Token header")
    return token
