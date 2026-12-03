"""Subscribe-before-snapshot SSE generator for background job progress (ADR-008, ADR-011).

Protocol guarantee:
1. Subscribe to Redis Pub/Sub channel `sp:jobs:{tenant_id}:{job_id}` and await subscription confirmation.
2. Buffer any notifications arriving while reading authoritative PG snapshot + monotonic `version`.
3. Emit `event: snapshot` with snapshot data.
4. Flush buffered notifications strictly with `version > snapshot.version`.
5. Continue streaming real-time notifications + periodic PG snapshot fallback until terminal state
   (`completed` | `failed` | `cancelled`) or max stream duration (<= 15m JWT lifetime).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import UUID

import redis.asyncio as aioredis
from sqlalchemy import text

from app.core.db.tenant import tenant_transaction

TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled"})


def job_channel_name(tenant_id: UUID, job_id: UUID) -> str:
    return f"sp:jobs:{tenant_id}:{job_id}"


async def publish_job_notification(redis_url: str, *, tenant_id: UUID, job_id: UUID, payload: dict) -> None:
    """Best-effort real-time wakeup publish to Redis Pub/Sub (PG remains source of truth)."""
    client = aioredis.from_url(redis_url, socket_connect_timeout=2.0, socket_timeout=2.0)
    try:
        await client.publish(job_channel_name(tenant_id, job_id), json.dumps(payload))
    finally:
        await client.aclose()


def _format_sse(event: str, data: dict, event_id: int | str | None = None) -> str:
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


async def _fetch_job_snapshot(app_session_factory, *, tenant_id: UUID, job_id: UUID) -> dict | None:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id, job_type, resource_pool, resource_id, status,
                           progress_pct, stage, version, cancel_requested,
                           error_code, error_detail, updated_at
                    FROM background_jobs
                    WHERE tenant_id = :tid AND id = :jid
                    """
                ),
                {"tid": tenant_id, "jid": job_id},
            )
        ).mappings().one_or_none()
        if row is None:
            return None
        return {
            "schema_version": "1.0",
            "job_id": str(row["id"]),
            "job_type": str(row["job_type"]),
            "resource_pool": str(row["resource_pool"]),
            "resource_id": str(row["resource_id"]) if row["resource_id"] else None,
            "status": str(row["status"]),
            "progress_pct": int(row["progress_pct"] or 0),
            "stage": str(row["stage"] or ""),
            "version": int(row["version"]),
            "cancel_requested": bool(row["cancel_requested"]),
            "error_code": row["error_code"],
            "error_detail": row["error_detail"],
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }


async def stream_job_events(
    app_session_factory,
    *,
    redis_url: str,
    tenant_id: UUID,
    job_id: UUID,
    poll_fallback_seconds: float = 5.0,
    keepalive_seconds: float = 20.0,
    max_duration_seconds: float = 840.0,
    reauthorize_fn: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames with subscribe-before-snapshot terminal-state guarantee."""
    started = time.monotonic()
    channel = job_channel_name(tenant_id, job_id)
    buffered: list[dict] = []

    redis_client = aioredis.from_url(redis_url, socket_connect_timeout=2.0, socket_timeout=5.0)
    pubsub = redis_client.pubsub()
    subscribed = False

    try:
        try:
            # 1. Subscribe BEFORE snapshot read and wait for subscribe confirmation
            await pubsub.subscribe(channel)
            sub_msg = await asyncio.wait_for(pubsub.get_message(ignore_subscribe_messages=False, timeout=2.0), timeout=3.0)
            subscribed = sub_msg is not None
        except Exception:  # noqa: BLE001
            subscribed = False

        # 2. Drain any immediately arriving pubsub messages into buffer while taking PG snapshot
        async def _drain_buffer() -> None:
            if not subscribed:
                return
            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.01)
                if msg is None:
                    break
                if msg.get("type") == "message":
                    with contextlib.suppress(Exception):
                        raw = msg["data"]
                        parsed = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                        if isinstance(parsed, dict):
                            buffered.append(parsed)

        snapshot = await _fetch_job_snapshot(app_session_factory, tenant_id=tenant_id, job_id=job_id)
        await _drain_buffer()

        if snapshot is None:
            yield _format_sse("error", {"code": "JOB_NOT_FOUND", "detail": "Background job not found"})
            return

        last_version = int(snapshot["version"])
        yield _format_sse("snapshot", snapshot, event_id=last_version)
        if snapshot["status"] in TERMINAL_JOB_STATUSES:
            yield _format_sse(snapshot["status"], snapshot, event_id=last_version)
            return

        # 3. Replay buffered events strictly newer than snapshot.version
        buffered.sort(key=lambda item: int(item.get("version", 0)))
        for msg in buffered:
            ver = int(msg.get("version", 0))
            if ver > last_version:
                last_version = ver
                ev_name = msg["status"] if msg.get("status") in TERMINAL_JOB_STATUSES else "progress"
                yield _format_sse(ev_name, msg, event_id=last_version)
                if msg.get("status") in TERMINAL_JOB_STATUSES:
                    return

        # 4. Stream live Redis messages + periodic PG snapshot fallback until terminal state
        last_poll = time.monotonic()
        last_keepalive = time.monotonic()
        while (time.monotonic() - started) < max_duration_seconds:
            if subscribed:
                try:
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                except Exception:  # noqa: BLE001
                    subscribed = False
                    msg = None
                if msg is not None and msg.get("type") == "message":
                    with contextlib.suppress(Exception):
                        raw = msg["data"]
                        parsed = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                        ver = int(parsed.get("version", 0))
                        if ver > last_version:
                            last_version = ver
                            ev_name = parsed["status"] if parsed.get("status") in TERMINAL_JOB_STATUSES else "progress"
                            yield _format_sse(ev_name, parsed, event_id=last_version)
                            if parsed.get("status") in TERMINAL_JOB_STATUSES:
                                return
            else:
                await asyncio.sleep(1.0)

            now = time.monotonic()
            if (now - last_poll) >= poll_fallback_seconds:
                last_poll = now
                if reauthorize_fn is not None:
                    still_allowed = await reauthorize_fn()
                    if not still_allowed:
                        yield _format_sse(
                            "error",
                            {"code": "AUTHZ_REVOKED", "detail": "Session or project authorization revoked"},
                        )
                        return
                snap = await _fetch_job_snapshot(app_session_factory, tenant_id=tenant_id, job_id=job_id)
                if snap is None:
                    return
                snap_ver = int(snap["version"])
                if snap_ver > last_version or snap["status"] in TERMINAL_JOB_STATUSES:
                    last_version = max(last_version, snap_ver)
                    ev_name = snap["status"] if snap["status"] in TERMINAL_JOB_STATUSES else "progress"
                    yield _format_sse(ev_name, snap, event_id=last_version)
                    if snap["status"] in TERMINAL_JOB_STATUSES:
                        return

            if (now - last_keepalive) >= keepalive_seconds:
                last_keepalive = now
                yield ": keepalive\n\n"
    finally:
        with contextlib.suppress(Exception):
            if subscribed:
                await pubsub.unsubscribe(channel)
            await pubsub.aclose()
        await redis_client.aclose()
