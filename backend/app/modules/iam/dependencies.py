"""Per-request authoritative principal resolution, scoped API keys & RBAC guards (ADR-010, M4.2)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.db.tenant import auth_transaction
from app.core.security import constant_time_equal_bytes, decode_access_jwt, sha256_bytes

_API_KEY_ALLOWED_GET_PATTERNS = (
    re.compile(r"^/api/v1/projects/[0-9a-fA-F-]+/runs$"),
    re.compile(r"^/api/v1/runs/[0-9a-fA-F-]+/reports$"),
)


@dataclass(frozen=True)
class CurrentPrincipal:
    user_id: UUID
    tenant_id: UUID
    tenant_slug: str
    tenant_name: str
    email: str
    display_name: str
    role: str
    authz_version: int
    session_family_id: UUID | None = None
    token_exp: int = 0
    is_api_key: bool = False
    api_key_scopes: frozenset[str] = frozenset()
    api_key_project_id: UUID | None = None


async def _authenticate_api_key(request: Request, raw_token: str) -> CurrentPrincipal:
    """Authenticate a scoped read-only sp_live_<public_id>.<secret> key via sp_auth."""
    # Strict allowlist: API keys may ONLY invoke selected read-only GET endpoints
    path = request.url.path
    if request.method.upper() != "GET" or not any(p.match(path) for p in _API_KEY_ALLOWED_GET_PATTERNS):
        raise HTTPException(
            status_code=403,
            detail="API key is restricted to scoped read-only run/report metadata endpoints (API_KEY_ROUTE_FORBIDDEN)",
        )

    body = raw_token.removeprefix("sp_live_")
    public_id, sep, secret_part = body.partition(".")
    if not sep or not public_id or not secret_part:
        raise HTTPException(
            status_code=401,
            detail="Malformed API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth_factory = getattr(request.app.state, "auth_session_factory", None)
    if auth_factory is None:
        raise HTTPException(status_code=503, detail="Authorization store unavailable")

    try:
        async with auth_transaction(auth_factory) as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT k.id, k.tenant_id, k.service_principal_id, k.name, k.project_id,
                               k.secret_sha256, k.scopes, k.expires_at, k.revoked_at,
                               sp.role AS sp_role, sp.status AS sp_status,
                               t.slug AS tenant_slug, t.name AS tenant_name, t.status AS tenant_status
                        FROM auth_api_keys k
                        JOIN auth_service_principals sp ON sp.id = k.service_principal_id
                        JOIN auth_tenants_directory t ON t.id = k.tenant_id
                        WHERE k.public_id = :pub
                        """
                    ),
                    {"pub": public_id},
                )
            ).mappings().one_or_none()
            if row is None:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid API key",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if not constant_time_equal_bytes(bytes(row["secret_sha256"]), sha256_bytes(secret_part)):
                raise HTTPException(
                    status_code=401,
                    detail="Invalid API key",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            from datetime import UTC, datetime

            if (
                row["revoked_at"] is not None
                or row["expires_at"] <= datetime.now(UTC)
                or row["sp_status"] != "active"
                or row["tenant_status"] != "active"
            ):
                raise HTTPException(
                    status_code=401,
                    detail="API key expired, revoked, or service principal disabled",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            await session.execute(
                text("UPDATE auth_api_keys SET last_used_at = now() WHERE id = :kid"),
                {"kid": row["id"]},
            )
    except HTTPException:
        raise
    except (SQLAlchemyError, OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="Authorization store unavailable") from exc

    request.state.is_api_key = True
    return CurrentPrincipal(
        user_id=row["service_principal_id"],
        tenant_id=row["tenant_id"],
        tenant_slug=str(row["tenant_slug"]),
        tenant_name=str(row["tenant_name"]),
        email=f"sp+{public_id}@service.local",
        display_name=str(row["name"]),
        role=str(row["sp_role"]),
        authz_version=0,
        session_family_id=None,
        token_exp=0,
        is_api_key=True,
        api_key_scopes=frozenset(row["scopes"] or []),
        api_key_project_id=row.get("project_id"),
    )


async def get_current_principal(request: Request) -> CurrentPrincipal:
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    clean_token = token.strip()
    if scheme.lower() != "bearer" or not clean_token:
        raise HTTPException(
            status_code=401,
            detail="Missing Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if clean_token.startswith("sp_live_"):
        return await _authenticate_api_key(request, clean_token)

    settings = request.app.state.settings
    try:
        claims = decode_access_jwt(
            clean_token,
            secret=settings.jwt_secret,
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
        )
        user_id = UUID(str(claims["sub"]))
        tenant_id = UUID(str(claims["tid"]))
        session_family_id = UUID(str(claims["sid"]))
        token_authz_version = int(claims["authz_version"])
        token_exp = int(claims.get("exp") or 0)
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    auth_factory = getattr(request.app.state, "auth_session_factory", None)
    if auth_factory is None:
        raise HTTPException(status_code=503, detail="Authorization store unavailable")

    try:
        async with auth_transaction(auth_factory) as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT u.status AS user_status, u.email_normalized AS email, u.display_name,
                               t.status AS tenant_status, t.slug AS tenant_slug, t.name AS tenant_name,
                               m.status AS member_status, m.role, m.authz_version,
                               EXISTS (
                                   SELECT 1 FROM auth_refresh_tokens rt
                                   WHERE rt.family_id = :fid
                                     AND rt.tenant_id = :tid
                                     AND rt.user_id = :uid
                                     AND rt.revoked_at IS NULL
                                     AND rt.consumed_at IS NULL
                                     AND rt.expires_at > now()
                               ) AS session_active
                        FROM auth_memberships m
                        JOIN auth_users u ON u.id = m.user_id
                        JOIN auth_tenants_directory t ON t.id = m.tenant_id
                        WHERE m.tenant_id = :tid AND m.user_id = :uid
                        """
                    ),
                    {"tid": tenant_id, "uid": user_id, "fid": session_family_id},
                )
            ).mappings().one_or_none()
    except (SQLAlchemyError, OSError, RuntimeError) as exc:
        # Strict fail-closed when authoritative authorization store is unavailable.
        raise HTTPException(status_code=503, detail="Authorization store unavailable") from exc

    if (
        row is None
        or row["user_status"] != "active"
        or row["tenant_status"] != "active"
        or row["member_status"] != "active"
        or not row["session_active"]
        or int(row["authz_version"]) != token_authz_version
    ):
        raise HTTPException(
            status_code=401,
            detail="Session revoked or authorization state changed",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return CurrentPrincipal(
        user_id=user_id,
        tenant_id=tenant_id,
        tenant_slug=row["tenant_slug"],
        tenant_name=row["tenant_name"],
        email=row["email"],
        display_name=row["display_name"],
        role=row["role"],
        authz_version=int(row["authz_version"]),
        session_family_id=session_family_id,
        token_exp=token_exp,
        is_api_key=False,
    )


def require_roles(*allowed_roles: str) -> Callable[..., CurrentPrincipal]:
    allowed = set(allowed_roles)

    def _guard(
        principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
    ) -> CurrentPrincipal:
        if principal.is_api_key:
            raise HTTPException(status_code=403, detail="API keys cannot access role-restricted endpoints")
        if principal.role not in allowed:
            raise HTTPException(status_code=403, detail="Insufficient role permissions")
        return principal

    return _guard
