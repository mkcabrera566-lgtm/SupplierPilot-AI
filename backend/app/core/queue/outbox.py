"""Transactional Outbox Publisher using FOR UPDATE SKIP LOCKED (ADR-008)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text

from app.core.db.tenant import tenant_transaction


@dataclass(frozen=True)
class OutboxRecord:
    id: UUID
    tenant_id: UUID
    event_type: str
    target_queue: str
    payload: dict
    attempts: int


MAX_OUTBOX_ATTEMPTS = 10


async def publish_pending_outbox(
    app_session_factory,
    *,
    tenant_id: UUID,
    dispatch_fn: Callable[[OutboxRecord], None],
    batch_size: int = 50,
) -> int:
    """Publish pending outbox events for a tenant with FOR UPDATE SKIP LOCKED.

    At-least-once delivery: if crash occurs after dispatch_fn() but before COMMIT,
    the event remains pending and is safely redelivered (consumer deduplicates via DB lease/fencing).
    """
    published_count = 0
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, tenant_id, event_type, target_queue, payload_json, attempts
                    FROM outbox_events
                    WHERE tenant_id = :tid
                      AND status = 'pending'
                      AND available_at <= clock_timestamp()
                    ORDER BY created_at ASC
                    LIMIT :lim
                    FOR UPDATE SKIP LOCKED
                    """
                ),
                {"tid": tenant_id, "lim": batch_size},
            )
        ).mappings().all()

        for row in rows:
            rec = OutboxRecord(
                id=row["id"],
                tenant_id=row["tenant_id"],
                event_type=str(row["event_type"]),
                target_queue=str(row["target_queue"]),
                payload=dict(row["payload_json"] or {}),
                attempts=int(row["attempts"]),
            )
            try:
                dispatch_fn(rec)
            except Exception:  # noqa: BLE001
                next_attempts = rec.attempts + 1
                new_status = "dead" if next_attempts >= MAX_OUTBOX_ATTEMPTS else "pending"
                await session.execute(
                    text(
                        """
                        UPDATE outbox_events
                        SET attempts = :att,
                            status = :st,
                            available_at = clock_timestamp() + make_interval(secs => :backoff)
                        WHERE tenant_id = :tid AND id = :oid
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "oid": rec.id,
                        "att": next_attempts,
                        "st": new_status,
                        "backoff": min(300, 5 * next_attempts),
                    },
                )
                # ADR-008: When outbox delivery is dead, transition associated queued job to failed and release slot.
                if new_status == "dead" and rec.payload.get("job_id"):
                    dead_jid = UUID(str(rec.payload["job_id"]))
                    pool = await session.scalar(
                        text(
                            """
                            UPDATE background_jobs
                            SET status = 'failed',
                                stage = 'outbox_dead',
                                error_code = 'OUTBOX_DELIVERY_DEAD',
                                error_detail = 'Exceeded max outbox dispatch attempts',
                                version = version + 1,
                                updated_at = clock_timestamp()
                            WHERE tenant_id = :tid AND id = :jid AND status = 'queued'
                            RETURNING resource_pool
                            """
                        ),
                        {"tid": tenant_id, "jid": dead_jid},
                    )
                    await session.execute(
                        text(
                            """
                            UPDATE job_steps
                            SET status = 'failed', updated_at = clock_timestamp()
                            WHERE tenant_id = :tid AND job_id = :jid AND status = 'queued'
                            """
                        ),
                        {"tid": tenant_id, "jid": dead_jid},
                    )
                    if pool:
                        await session.execute(
                            text(
                                """
                                UPDATE tenant_admission_quotas
                                SET active_slots = GREATEST(active_slots - 1, 0),
                                    updated_at = clock_timestamp()
                                WHERE tenant_id = :tid AND resource_pool = :pool
                                """
                            ),
                            {"tid": tenant_id, "pool": str(pool)},
                        )
            else:
                await session.execute(
                    text(
                        """
                        UPDATE outbox_events
                        SET status = 'published',
                            attempts = attempts + 1,
                            published_at = clock_timestamp()
                        WHERE tenant_id = :tid AND id = :oid
                        """
                    ),
                    {"tid": tenant_id, "oid": rec.id},
                )
                published_count += 1
    return published_count
