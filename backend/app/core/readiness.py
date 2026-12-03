"""Rate-limited cached dependency readiness probe (ADR-012)."""

from __future__ import annotations

import time
from dataclasses import dataclass

import anyio
import redis.asyncio as aioredis
from sqlalchemy import text

COMPATIBLE_ALEMBIC_REVISIONS = frozenset(
    {
        "0001_m1_foundation",
        "0002_m1_anonymous_csrf_sessions",
        "0003_m1_readiness_alembic_read",
    }
)


@dataclass
class ReadinessSnapshot:
    checked_at: float
    ready: bool
    details: dict[str, str]


class ReadinessChecker:
    def __init__(self, ttl_seconds: float = 5.0) -> None:
        self._ttl = ttl_seconds
        self._cached: ReadinessSnapshot | None = None

    async def check(self, app_state) -> ReadinessSnapshot:
        now = time.monotonic()
        if self._cached is not None and (now - self._cached.checked_at) < self._ttl:
            return self._cached

        details: dict[str, str] = {}
        ok = True

        # 1. PostgreSQL + compatible Alembic revision range (no write side effects!)
        auth_engine = getattr(app_state, "auth_engine", None)
        app_engine = getattr(app_state, "app_engine", None)
        if auth_engine is None or app_engine is None:
            details["postgres"] = "unconfigured"
            ok = False
        else:
            try:
                async with app_engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                    rev = await conn.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))
                if rev in COMPATIBLE_ALEMBIC_REVISIONS:
                    details["postgres"] = f"ok ({rev})"
                else:
                    details["postgres"] = f"incompatible_revision ({rev})"
                    ok = False
            except Exception as exc:  # noqa: BLE001
                details["postgres"] = f"error ({type(exc).__name__})"
                ok = False

        # 2. Redis ping
        settings = getattr(app_state, "settings", None)
        if settings is None or not settings.redis_url:
            details["redis"] = "unconfigured"
            ok = False
        else:
            client = aioredis.from_url(
                settings.redis_url, socket_connect_timeout=2, socket_timeout=2
            )
            try:
                pong = await client.ping()
                details["redis"] = "ok" if pong else "error"
                if not pong:
                    ok = False
            except Exception as exc:  # noqa: BLE001
                details["redis"] = f"error ({type(exc).__name__})"
                ok = False
            finally:
                await client.aclose()

        # 3. Storage read/access check (no write side effect on every probe!)
        storage = getattr(app_state, "storage", None)
        if storage is None:
            details["storage"] = "unconfigured"
            ok = False
        else:
            try:
                healthy = await anyio.to_thread.run_sync(storage.health_check)
                details["storage"] = "ok" if healthy else "error"
                if not healthy:
                    ok = False
            except Exception as exc:  # noqa: BLE001
                details["storage"] = f"error ({type(exc).__name__})"
                ok = False

        snap = ReadinessSnapshot(checked_at=now, ready=ok, details=details)
        self._cached = snap
        return snap
