"""Single-flight rate-limited cached dependency readiness probe with strict timeouts (ADR-012)."""

from __future__ import annotations

import asyncio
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
        "0004_m1_upload_idempotency",
        "0005_m2_parsing_rag_queue",
        "0006_m3_audit_hitl_budget",
        "0007_m3_hardening",
        "0008_m3_pkg_immutability",
        "0009_m4_authz_guard",
        "0010_m4_reports_capa",
        "0011_m4_model_config",
        "0012_m4_service_keys",
        "0013_api_key_live_authz",
        "0014_pilot_project_purge",
    }
)


@dataclass
class ReadinessSnapshot:
    checked_at: float
    ready: bool
    details: dict[str, str]


class ReadinessChecker:
    def __init__(self, ttl_seconds: float = 5.0, probe_timeout_seconds: float = 2.0) -> None:
        self._ttl = ttl_seconds
        self._timeout = probe_timeout_seconds
        self._cached: ReadinessSnapshot | None = None
        self._lock = asyncio.Lock()

    async def check(self, app_state) -> ReadinessSnapshot:
        now = time.monotonic()
        if self._cached is not None and (now - self._cached.checked_at) < self._ttl:
            return self._cached

        # Coalesce concurrent readiness bursts under single-flight lock.
        async with self._lock:
            now = time.monotonic()
            if self._cached is not None and (now - self._cached.checked_at) < self._ttl:
                return self._cached

            details: dict[str, str] = {}
            ok = True

            auth_engine = getattr(app_state, "auth_engine", None)
            app_engine = getattr(app_state, "app_engine", None)
            if auth_engine is None or app_engine is None:
                details["postgres"] = "unconfigured"
                ok = False
            else:
                try:
                    async def _probe_pg():
                        async with app_engine.connect() as conn:
                            await conn.execute(text("SELECT 1"))
                            return await conn.scalar(
                                text("SELECT version_num FROM alembic_version LIMIT 1")
                            )

                    rev = await asyncio.wait_for(_probe_pg(), timeout=self._timeout)
                    if rev in COMPATIBLE_ALEMBIC_REVISIONS:
                        details["postgres"] = f"ok ({rev})"
                    else:
                        details["postgres"] = f"incompatible_revision ({rev})"
                        ok = False
                except Exception as exc:  # noqa: BLE001
                    details["postgres"] = f"error ({type(exc).__name__})"
                    ok = False

            settings = getattr(app_state, "settings", None)
            if settings is None or not settings.redis_url:
                details["redis"] = "unconfigured"
                ok = False
            else:
                client = aioredis.from_url(
                    settings.redis_url,
                    socket_connect_timeout=self._timeout,
                    socket_timeout=self._timeout,
                )
                try:
                    pong = await asyncio.wait_for(client.ping(), timeout=self._timeout)
                    details["redis"] = "ok" if pong else "error"
                    if not pong:
                        ok = False
                except Exception as exc:  # noqa: BLE001
                    details["redis"] = f"error ({type(exc).__name__})"
                    ok = False
                finally:
                    await client.aclose()

            storage = getattr(app_state, "storage", None)
            if storage is None:
                details["storage"] = "unconfigured"
                ok = False
            else:
                try:
                    healthy = await asyncio.wait_for(
                        anyio.to_thread.run_sync(storage.health_check), timeout=self._timeout
                    )
                    details["storage"] = "ok" if healthy else "error"
                    if not healthy:
                        ok = False
                except Exception as exc:  # noqa: BLE001
                    details["storage"] = f"error ({type(exc).__name__})"
                    ok = False

            snap = ReadinessSnapshot(checked_at=time.monotonic(), ready=ok, details=details)
            self._cached = snap
            return snap
