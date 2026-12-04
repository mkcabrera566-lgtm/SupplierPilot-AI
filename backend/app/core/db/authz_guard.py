"""Transactional live authorization guard via SECURITY DEFINER PG lock function (M4.1 / ADR-010)."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession


async def assert_live_authz_in_tx(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    user_id: UUID,
    expected_authz_version: int | None,
    session_family_id: UUID | None,
    allowed_roles: Sequence[str],
) -> tuple[str, int]:
    """Serialize high-risk business commits against IAM revocation inside the SAME PG transaction.

    Calls ``public.sp_assert_live_authz(...)`` which acquires ``FOR SHARE`` row locks on
    ``auth_memberships -> auth_users -> auth_tenants_directory -> auth_session_families``
    and holds them until the calling ``tenant_transaction`` commits or rolls back.
    """
    try:
        row = (
            await session.execute(
                text(
                    """
                    SELECT role, authz_version
                    FROM public.sp_assert_live_authz(
                        CAST(:tid AS uuid),
                        CAST(:uid AS uuid),
                        :ver,
                        CAST(:fid AS uuid),
                        CAST(:roles AS text[])
                    )
                    """
                ),
                {
                    "tid": tenant_id,
                    "uid": user_id,
                    "ver": expected_authz_version,
                    "fid": session_family_id,
                    "roles": list(allowed_roles),
                },
            )
        ).mappings().one()
        return str(row["role"]), int(row["authz_version"])
    except DBAPIError as exc:
        msg = str(exc.orig or exc)
        if "SP_AUTHZ_ROLE_DENIED" in msg:
            raise HTTPException(
                status_code=403,
                detail="Actor role denied or revoked prior to commit",
            ) from exc
        if "SP_AUTHZ_TENANT_MISMATCH" in msg:
            raise HTTPException(
                status_code=403,
                detail="Tenant authorization context mismatch",
            ) from exc
        if "SP_AUTHZ_SESSION_REVOKED" in msg or "SP_AUTHZ_REVOKED" in msg:
            raise HTTPException(
                status_code=401,
                detail="Session or membership revoked prior to transaction commit",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        raise
