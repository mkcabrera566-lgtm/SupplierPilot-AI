"""Auth Control Plane service running exclusively on sp_auth role (ADR-002, ADR-010)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db.tenant import auth_transaction
from app.core.ids import new_uuid7
from app.core.security import (
    constant_time_equal_bytes,
    create_access_jwt,
    generate_opaque_token,
    sha256_bytes,
    verify_password,
)
from app.modules.iam.schemas import MemberItem, PrincipalResponse


@dataclass(frozen=True)
class IssuedSession:
    access_token: str
    refresh_token: str
    csrf_token: str
    expires_in: int
    principal: PrincipalResponse


async def _write_auth_audit(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    actor_id: UUID | None,
    action: str,
    target_type: str,
    target_id: UUID | None,
    request_id: str | None,
    payload: dict[str, Any],
) -> None:
    await session.execute(
        text(
            """
            INSERT INTO audit_events (
                occurred_at, id, tenant_id, actor_type, actor_id,
                action, target_type, target_id, request_id, payload_json
            )
            VALUES (
                now(), :id, :tenant_id, :actor_type, :actor_id,
                :action, :target_type, :target_id, :request_id, CAST(:payload AS jsonb)
            )
            """
        ),
        {
            "id": new_uuid7(),
            "tenant_id": tenant_id,
            "actor_type": "user" if actor_id else "anonymous",
            "actor_id": actor_id,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "request_id": request_id,
            "payload": json.dumps(payload),
        },
    )


import time
from collections import defaultdict, deque

_LOGIN_FAIL_WINDOWS: dict[str, deque[float]] = defaultdict(deque)
_LOGIN_RATE_LIMIT_MAX = 10
_LOGIN_RATE_LIMIT_WINDOW_S = 300.0


def _check_login_rate_limit(rate_key: str) -> None:
    now = time.monotonic()
    q = _LOGIN_FAIL_WINDOWS[rate_key]
    while q and (now - q[0]) > _LOGIN_RATE_LIMIT_WINDOW_S:
        q.popleft()
    if len(q) >= _LOGIN_RATE_LIMIT_MAX:
        raise HTTPException(
            status_code=429,
            detail="Too many failed login attempts; please retry later",
            headers={"Retry-After": "60"},
        )


def _record_login_failure(rate_key: str) -> None:
    _LOGIN_FAIL_WINDOWS[rate_key].append(time.monotonic())


async def issue_csrf_bootstrap(
    auth_session_factory,
    *,
    existing_refresh_cookie: str | None = None,
) -> tuple[str | None, str]:
    """Issue a CSRF token.

    If a valid active refresh cookie is present (e.g. after browser F5 reload),
    re-bind a fresh CSRF token onto that active refresh session so the client can
    call /auth/refresh without forcing re-login (ADR-010). Otherwise create an
    anonymous pre-login CSRF session.
    """
    csrf_token = generate_opaque_token(32)
    csrf_hash = sha256_bytes(csrf_token)

    if existing_refresh_cookie:
        async with auth_transaction(auth_session_factory) as session:
            updated = await session.execute(
                text(
                    """
                    UPDATE auth_refresh_tokens
                    SET csrf_token_sha256 = :csrf_hash
                    WHERE token_sha256 = :token_hash
                      AND consumed_at IS NULL
                      AND revoked_at IS NULL
                      AND expires_at > now()
                    """
                ),
                {"csrf_hash": csrf_hash, "token_hash": sha256_bytes(existing_refresh_cookie)},
            )
            if updated.rowcount == 1:
                return None, csrf_token

    session_cookie_token = generate_opaque_token(32)
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    async with auth_transaction(auth_session_factory) as session:
        await session.execute(
            text(
                """
                INSERT INTO auth_csrf_sessions (
                    id, tenant_id, user_id, token_sha256, csrf_token_sha256, expires_at
                )
                VALUES (:id, NULL, NULL, :sid_hash, :csrf_hash, :expires_at)
                """
            ),
            {
                "id": new_uuid7(),
                "sid_hash": sha256_bytes(session_cookie_token),
                "csrf_hash": csrf_hash,
                "expires_at": expires_at,
            },
        )
    return session_cookie_token, csrf_token


async def login_with_password(
    auth_session_factory,
    settings: Settings,
    *,
    email: str,
    password: str,
    tenant_slug: str | None,
    csrf_cookie_token: str | None,
    csrf_header_token: str,
    client_ip: str = "unknown",
    request_id: str | None,
) -> IssuedSession:
    if not csrf_cookie_token:
        raise HTTPException(status_code=403, detail="Missing CSRF session cookie")

    norm_email = email.strip().lower()
    rate_key = f"{client_ip}:{norm_email}"
    _check_login_rate_limit(rate_key)

    auth_failed = False
    async with auth_transaction(auth_session_factory) as session:
        csrf_row = (
            await session.execute(
                text(
                    """
                    SELECT id, csrf_token_sha256, expires_at, consumed_at
                    FROM auth_csrf_sessions
                    WHERE token_sha256 = :sid_hash
                    FOR UPDATE
                    """
                ),
                {"sid_hash": sha256_bytes(csrf_cookie_token)},
            )
        ).mappings().one_or_none()
        now = datetime.now(UTC)
        if (
            csrf_row is None
            or csrf_row["consumed_at"] is not None
            or csrf_row["expires_at"] <= now
            or not constant_time_equal_bytes(
                bytes(csrf_row["csrf_token_sha256"]),
                sha256_bytes(csrf_header_token),
            )
        ):
            raise HTTPException(status_code=403, detail="Invalid or expired CSRF token")

        user_row = (
            await session.execute(
                text(
                    """
                    SELECT id, email_normalized, password_hash, display_name, status
                    FROM auth_users
                    WHERE email_normalized = :email
                    """
                ),
                {"email": norm_email},
            )
        ).mappings().one_or_none()

        pw_ok = verify_password(password, user_row["password_hash"] if user_row else None)
        if user_row is None or user_row["status"] != "active" or not pw_ok:
            _record_login_failure(rate_key)
            if user_row is not None:
                first_tid = await session.scalar(
                    text("SELECT tenant_id FROM auth_memberships WHERE user_id = :uid LIMIT 1"),
                    {"uid": user_row["id"]},
                )
                if first_tid is not None:
                    await _write_auth_audit(
                        session,
                        tenant_id=first_tid,
                        actor_id=user_row["id"],
                        action="auth.login_failed",
                        target_type="user",
                        target_id=user_row["id"],
                        request_id=request_id,
                        payload={"reason": "invalid_credentials"},
                    )
            auth_failed = True
        else:
            memberships = (
                await session.execute(
                    text(
                        """
                        SELECT m.tenant_id, m.role, m.authz_version, t.slug, t.name
                        FROM auth_memberships m
                        JOIN auth_tenants_directory t ON t.id = m.tenant_id
                        WHERE m.user_id = :user_id
                          AND m.status = 'active'
                          AND t.status = 'active'
                        ORDER BY t.slug
                        """
                    ),
                    {"user_id": user_row["id"]},
                )
            ).mappings().all()

            if not memberships:
                raise HTTPException(status_code=403, detail="No active tenant membership")

            selected = None
            if tenant_slug:
                for item in memberships:
                    if item["slug"] == tenant_slug:
                        selected = item
                        break
                if selected is None:
                    raise HTTPException(status_code=403, detail="Tenant access denied")
            elif len(memberships) == 1:
                selected = memberships[0]
            else:
                raise HTTPException(
                    status_code=400,
                    detail="Multiple tenants available; specify tenant_slug",
                )

            await session.execute(
                text("UPDATE auth_csrf_sessions SET consumed_at = now() WHERE id = :id"),
                {"id": csrf_row["id"]},
            )

            issued = await _issue_session_tokens(
                session,
                settings,
                user_id=user_row["id"],
                email=user_row["email_normalized"],
                display_name=user_row["display_name"],
                tenant_id=selected["tenant_id"],
                tenant_slug=selected["slug"],
                tenant_name=selected["name"],
                role=selected["role"],
                authz_version=selected["authz_version"],
                family_id=new_uuid7(),
            )
            await _write_auth_audit(
                session,
                tenant_id=selected["tenant_id"],
                actor_id=user_row["id"],
                action="auth.login_succeeded",
                target_type="user",
                target_id=user_row["id"],
                request_id=request_id,
                payload={"tenant_slug": selected["slug"]},
            )
            return issued

    if auth_failed:
        raise HTTPException(status_code=401, detail="Invalid email or password")
    raise HTTPException(status_code=401, detail="Invalid email or password")


async def refresh_session_safe(
    auth_session_factory,
    settings: Settings,
    *,
    refresh_cookie_token: str | None,
    csrf_header_token: str,
    request_id: str | None,
) -> IssuedSession:
    if not refresh_cookie_token:
        raise HTTPException(status_code=401, detail="Missing refresh token cookie")

    token_hash = sha256_bytes(refresh_cookie_token)
    replay_detected = False
    async with auth_transaction(auth_session_factory) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id, family_id, tenant_id, user_id, csrf_token_sha256,
                           expires_at, consumed_at, revoked_at
                    FROM auth_refresh_tokens
                    WHERE token_sha256 = :token_hash
                    FOR UPDATE
                    """
                ),
                {"token_hash": token_hash},
            )
        ).mappings().one_or_none()

        if row is None:
            raise HTTPException(status_code=401, detail="Invalid refresh token")

        if row["consumed_at"] is not None:
            # Lock membership -> session_families in deterministic order matching sp_assert_live_authz
            await session.execute(
                text(
                    """
                    SELECT 1 FROM auth_memberships
                    WHERE tenant_id = :tid AND user_id = :uid
                    FOR UPDATE
                    """
                ),
                {"tid": row["tenant_id"], "uid": row["user_id"]},
            )
            await session.execute(
                text(
                    """
                    UPDATE auth_session_families
                    SET status = 'revoked', revoked_at = COALESCE(revoked_at, now())
                    WHERE family_id = :family_id
                    """
                ),
                {"family_id": row["family_id"]},
            )
            await session.execute(
                text(
                    """
                    UPDATE auth_refresh_tokens
                    SET revoked_at = COALESCE(revoked_at, now())
                    WHERE family_id = :family_id
                    """
                ),
                {"family_id": row["family_id"]},
            )
            await _write_auth_audit(
                session,
                tenant_id=row["tenant_id"],
                actor_id=row["user_id"],
                action="auth.refresh_replay_detected",
                target_type="refresh_family",
                target_id=row["family_id"],
                request_id=request_id,
                payload={"revoked_token_id": str(row["id"])},
            )
            replay_detected = True
        else:
            if not constant_time_equal_bytes(
                bytes(row["csrf_token_sha256"]),
                sha256_bytes(csrf_header_token),
            ):
                raise HTTPException(status_code=403, detail="Invalid CSRF token")

            now = datetime.now(UTC)
            if row["revoked_at"] is not None or row["expires_at"] <= now:
                raise HTTPException(status_code=401, detail="Refresh token expired or revoked")

            authz = (
                await session.execute(
                    text(
                        """
                        SELECT u.status AS user_status, u.email_normalized, u.display_name,
                               t.status AS tenant_status, t.slug, t.name,
                               m.status AS member_status, m.role, m.authz_version
                        FROM auth_memberships m
                        JOIN auth_users u ON u.id = m.user_id
                        JOIN auth_tenants_directory t ON t.id = m.tenant_id
                        WHERE m.tenant_id = :tid AND m.user_id = :uid
                        FOR UPDATE OF m
                        """
                    ),
                    {"tid": row["tenant_id"], "uid": row["user_id"]},
                )
            ).mappings().one_or_none()

            if (
                authz is None
                or authz["user_status"] != "active"
                or authz["tenant_status"] != "active"
                or authz["member_status"] != "active"
            ):
                raise HTTPException(
                    status_code=401,
                    detail="Account or membership is no longer active",
                )

            await session.execute(
                text("UPDATE auth_refresh_tokens SET consumed_at = now() WHERE id = :id"),
                {"id": row["id"]},
            )

            issued = await _issue_session_tokens(
                session,
                settings,
                user_id=row["user_id"],
                email=authz["email_normalized"],
                display_name=authz["display_name"],
                tenant_id=row["tenant_id"],
                tenant_slug=authz["slug"],
                tenant_name=authz["name"],
                role=authz["role"],
                authz_version=authz["authz_version"],
                family_id=row["family_id"],
            )
            await _write_auth_audit(
                session,
                tenant_id=row["tenant_id"],
                actor_id=row["user_id"],
                action="auth.token_refreshed",
                target_type="refresh_family",
                target_id=row["family_id"],
                request_id=request_id,
                payload={},
            )
            return issued

    if replay_detected:
        raise HTTPException(status_code=401, detail="Refresh token reuse detected; session revoked")
    raise HTTPException(status_code=401, detail="Invalid refresh token")


async def logout_session(
    auth_session_factory,
    *,
    refresh_cookie_token: str | None,
    csrf_header_token: str,
    request_id: str | None,
) -> None:
    if not refresh_cookie_token:
        raise HTTPException(status_code=401, detail="Missing refresh token cookie")

    async with auth_transaction(auth_session_factory) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT family_id, tenant_id, user_id, csrf_token_sha256
                    FROM auth_refresh_tokens
                    WHERE token_sha256 = :token_hash
                    FOR UPDATE
                    """
                ),
                {"token_hash": sha256_bytes(refresh_cookie_token)},
            )
        ).mappings().one_or_none()

        if row is None:
            raise HTTPException(status_code=401, detail="Invalid refresh token")
        if not constant_time_equal_bytes(
            bytes(row["csrf_token_sha256"]),
            sha256_bytes(csrf_header_token),
        ):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")

        await session.execute(
            text(
                """
                SELECT 1 FROM auth_memberships
                WHERE tenant_id = :tid AND user_id = :uid
                FOR UPDATE
                """
            ),
            {"tid": row["tenant_id"], "uid": row["user_id"]},
        )
        await session.execute(
            text(
                """
                UPDATE auth_session_families
                SET status = 'revoked', revoked_at = COALESCE(revoked_at, now())
                WHERE family_id = :family_id
                """
            ),
            {"family_id": row["family_id"]},
        )
        await session.execute(
            text(
                """
                UPDATE auth_refresh_tokens
                SET revoked_at = COALESCE(revoked_at, now())
                WHERE family_id = :family_id
                """
            ),
            {"family_id": row["family_id"]},
        )
        await _write_auth_audit(
            session,
            tenant_id=row["tenant_id"],
            actor_id=row["user_id"],
            action="auth.logout",
            target_type="refresh_family",
            target_id=row["family_id"],
            request_id=request_id,
            payload={},
        )


async def list_tenant_members(auth_session_factory, tenant_id: UUID) -> list[MemberItem]:
    async with auth_transaction(auth_session_factory) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT m.user_id, u.email_normalized AS email, u.display_name,
                           m.role, m.status, m.authz_version
                    FROM auth_memberships m
                    JOIN auth_users u ON u.id = m.user_id
                    WHERE m.tenant_id = :tid
                    ORDER BY u.email_normalized
                    """
                ),
                {"tid": tenant_id},
            )
        ).mappings().all()
        return [MemberItem(**dict(row)) for row in rows]


async def update_member_access(
    auth_session_factory,
    *,
    tenant_id: UUID,
    target_user_id: UUID,
    actor_user_id: UUID,
    role: str | None,
    status: str | None,
    request_id: str | None,
) -> MemberItem:
    if role is None and status is None:
        raise HTTPException(status_code=400, detail="Provide role and/or status to update")

    async with auth_transaction(auth_session_factory) as session:
        existing = (
            await session.execute(
                text(
                    """
                    SELECT m.role, m.status, m.authz_version, u.email_normalized, u.display_name
                    FROM auth_memberships m
                    JOIN auth_users u ON u.id = m.user_id
                    WHERE m.tenant_id = :tid AND m.user_id = :uid
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "uid": target_user_id},
            )
        ).mappings().one_or_none()
        if existing is None:
            raise HTTPException(status_code=404, detail="Member not found")

        new_role = role or existing["role"]
        new_status = status or existing["status"]
        new_version = existing["authz_version"] + 1

        await session.execute(
            text(
                """
                UPDATE auth_memberships
                SET role = :role,
                    status = :status,
                    authz_version = :authz_version,
                    updated_at = now()
                WHERE tenant_id = :tid AND user_id = :uid
                """
            ),
            {
                "role": new_role,
                "status": new_status,
                "authz_version": new_version,
                "tid": tenant_id,
                "uid": target_user_id,
            },
        )
        # Immediately revoke all active session families and refresh tokens for this tenant membership.
        await session.execute(
            text(
                """
                UPDATE auth_session_families
                SET status = 'revoked', revoked_at = COALESCE(revoked_at, now())
                WHERE tenant_id = :tid AND user_id = :uid AND status = 'active'
                """
            ),
            {"tid": tenant_id, "uid": target_user_id},
        )
        await session.execute(
            text(
                """
                UPDATE auth_refresh_tokens
                SET revoked_at = COALESCE(revoked_at, now())
                WHERE tenant_id = :tid AND user_id = :uid AND revoked_at IS NULL
                """
            ),
            {"tid": tenant_id, "uid": target_user_id},
        )
        await _write_auth_audit(
            session,
            tenant_id=tenant_id,
            actor_id=actor_user_id,
            action="iam.member_updated",
            target_type="membership",
            target_id=target_user_id,
            request_id=request_id,
            payload={
                "old_role": existing["role"],
                "new_role": new_role,
                "old_status": existing["status"],
                "new_status": new_status,
                "new_authz_version": new_version,
            },
        )
        return MemberItem(
            user_id=target_user_id,
            email=existing["email_normalized"],
            display_name=existing["display_name"],
            role=new_role,
            status=new_status,
            authz_version=new_version,
        )


async def _issue_session_tokens(
    session: AsyncSession,
    settings: Settings,
    *,
    user_id: UUID,
    email: str,
    display_name: str,
    tenant_id: UUID,
    tenant_slug: str,
    tenant_name: str,
    role: Any,
    authz_version: int,
    family_id: UUID,
) -> IssuedSession:
    refresh_token = generate_opaque_token(32)
    csrf_token = generate_opaque_token(32)
    jti = str(new_uuid7())
    expires_at = datetime.now(UTC) + timedelta(days=settings.refresh_token_ttl_days)
    await session.execute(
        text(
            """
            INSERT INTO auth_session_families (family_id, tenant_id, user_id, status)
            VALUES (:family_id, :tenant_id, :user_id, 'active')
            ON CONFLICT (family_id) DO NOTHING
            """
        ),
        {"family_id": family_id, "tenant_id": tenant_id, "user_id": user_id},
    )
    await session.execute(
        text(
            """
            INSERT INTO auth_refresh_tokens (
                id, family_id, tenant_id, user_id,
                token_sha256, csrf_token_sha256, expires_at
            )
            VALUES (
                :id, :family_id, :tenant_id, :user_id,
                :token_hash, :csrf_hash, :expires_at
            )
            """
        ),
        {
            "id": new_uuid7(),
            "family_id": family_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "token_hash": sha256_bytes(refresh_token),
            "csrf_hash": sha256_bytes(csrf_token),
            "expires_at": expires_at,
        },
    )
    access_token = create_access_jwt(
        secret=settings.jwt_secret,
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        user_id=user_id,
        tenant_id=tenant_id,
        session_family_id=family_id,
        authz_version=authz_version,
        jti=jti,
        ttl_minutes=settings.access_token_ttl_minutes,
    )
    return IssuedSession(
        access_token=access_token,
        refresh_token=refresh_token,
        csrf_token=csrf_token,
        expires_in=settings.access_token_ttl_minutes * 60,
        principal=PrincipalResponse(
            user_id=user_id,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            tenant_name=tenant_name,
            email=email,
            display_name=display_name,
            role=role,
            authz_version=authz_version,
        ),
    )
