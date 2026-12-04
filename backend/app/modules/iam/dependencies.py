"""Per-request authoritative principal resolution and RBAC guards (ADR-010)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.db.tenant import auth_transaction
from app.core.security import decode_access_jwt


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


async def get_current_principal(request: Request) -> CurrentPrincipal:
    auth_header = request.headers.get("authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=401,
            detail="Missing Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    settings = request.app.state.settings
    try:
        claims = decode_access_jwt(
            token.strip(),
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
        if principal.role not in allowed:
            raise HTTPException(status_code=403, detail="Insufficient role permissions")
        return principal

    return _guard
