from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text


class TenantContextContaminationError(RuntimeError):
    pass


@asynccontextmanager
async def tenant_transaction(session_factory, tenant_id: UUID):
    async with session_factory() as session:  # noqa: SIM117
        async with session.begin():
            connection = await session.connection()
            current = await session.scalar(
                text("SELECT current_setting('app.current_tenant_id', true)")
            )
            if current:
                await connection.invalidate()
                raise TenantContextContaminationError("Connection has a stale tenant context")
            await session.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": str(tenant_id)},
            )
            yield session


@asynccontextmanager
async def auth_transaction(auth_session_factory):
    async with auth_session_factory() as session:  # noqa: SIM117
        async with session.begin():
            yield session
