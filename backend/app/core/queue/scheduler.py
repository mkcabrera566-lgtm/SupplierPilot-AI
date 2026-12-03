"""Pre-enqueue Deficit Round Robin (DRR) fair tenant admission scheduler (ADR-008)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text

from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7


@dataclass(frozen=True)
class AdmittedJob:
    tenant_id: UUID
    job_id: UUID
    step_id: UUID
    outbox_id: UUID
    resource_pool: str


async def _ensure_quota_row(
    session,
    *,
    tenant_id: UUID,
    resource_pool: str,
    default_max_concurrent: int,
    default_weight: int = 1,
) -> dict:
    await session.execute(
        text(
            """
            INSERT INTO tenant_admission_quotas (
                tenant_id, resource_pool, max_concurrent, active_slots, weight, deficit_counter
            )
            VALUES (:tid, :pool, :max_c, 0, :weight, 0)
            ON CONFLICT (tenant_id, resource_pool) DO NOTHING
            """
        ),
        {
            "tid": tenant_id,
            "pool": resource_pool,
            "max_c": default_max_concurrent,
            "weight": default_weight,
        },
    )
    row = (
        await session.execute(
            text(
                """
                SELECT tenant_id, resource_pool, max_concurrent, active_slots, weight, deficit_counter
                FROM tenant_admission_quotas
                WHERE tenant_id = :tid AND resource_pool = :pool
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "pool": resource_pool},
        )
    ).mappings().one()
    return dict(row)


async def admit_fair_batch(
    app_session_factory,
    *,
    tenant_ids: list[UUID],
    resource_pool: str = "parsing",
    global_max_concurrent: int = 8,
    default_tenant_max_concurrent: int = 2,
    max_admissions_per_tick: int = 10,
    cursor_offset: int = 0,
) -> list[AdmittedJob]:
    """Run one Deficit Round Robin (DRR) admission round across active tenants.

    Coordinates concurrent scheduler instances with a PostgreSQL session advisory lock
    (`pg_try_advisory_lock`) keyed on `resource_pool` so global capacity is never exceeded,
    and rotates the tenant visit order via `cursor_offset` so later tenants are never starved.
    Strictly uses `tenant_transaction(app_session_factory, tid)` per tenant so `sp_app` FORCE RLS
    is never weakened or bypassed.
    """
    admitted: list[AdmittedJob] = []
    if not tenant_ids or max_admissions_per_tick <= 0:
        return admitted

    # Rotate tenant list by cursor_offset for cross-tick fairness
    shift = cursor_offset % len(tenant_ids)
    ordered_tenants = tenant_ids[shift:] + tenant_ids[:shift]

    # Global pool admission serialization across multiple scheduler replicas via PG advisory lock
    async with app_session_factory() as lock_session:
        got_lock = await lock_session.scalar(
            text("SELECT pg_try_advisory_lock(hashtext(:lock_key))"),
            {"lock_key": f"sp_fair_admission:{resource_pool}"},
        )
        if not got_lock:
            return admitted
        try:
            # Measure current global active count across candidate tenants
            global_active = 0
            for tid in ordered_tenants:
                async with tenant_transaction(app_session_factory, tid) as session:
                    cnt = int(
                        await session.scalar(
                            text(
                                """
                                SELECT COUNT(*)
                                FROM background_jobs
                                WHERE tenant_id = :tid
                                  AND resource_pool = :pool
                                  AND status IN ('queued', 'running')
                                """
                            ),
                            {"tid": tid, "pool": resource_pool},
                        )
                        or 0
                    )
                    global_active += cnt

            if global_active >= global_max_concurrent:
                return admitted

            # Round-robin DRR passes: visit each tenant fairly, admitting 1 job per pass while quota & deficit allow
            made_progress = True
            while (
                made_progress
                and global_active < global_max_concurrent
                and len(admitted) < max_admissions_per_tick
            ):
                made_progress = False
                for tid in ordered_tenants:
                    if global_active >= global_max_concurrent or len(admitted) >= max_admissions_per_tick:
                        break

                    async with tenant_transaction(app_session_factory, tid) as session:
                        quota = await _ensure_quota_row(
                            session,
                            tenant_id=tid,
                            resource_pool=resource_pool,
                            default_max_concurrent=default_tenant_max_concurrent,
                        )
                        if int(quota["active_slots"]) >= int(quota["max_concurrent"]):
                            continue

                        # Check if tenant has a pending_admission job (priority + aging)
                        job = (
                            await session.execute(
                                text(
                                    """
                                    SELECT bj.id AS job_id, bj.job_type, bj.resource_id, js.id AS step_id, js.payload_json
                                    FROM background_jobs bj
                                    JOIN job_steps js
                                      ON js.tenant_id = bj.tenant_id AND js.job_id = bj.id
                                    WHERE bj.tenant_id = :tid
                                      AND bj.resource_pool = :pool
                                      AND bj.status = 'pending_admission'
                                      AND bj.cancel_requested = false
                                      AND js.status = 'queued'
                                    ORDER BY
                                        (bj.priority + LEAST(EXTRACT(EPOCH FROM (clock_timestamp() - bj.created_at))::integer / 60, 100)) DESC,
                                        bj.created_at ASC
                                    LIMIT 1
                                    FOR UPDATE OF bj SKIP LOCKED
                                    """
                                ),
                                {"tid": tid, "pool": resource_pool},
                            )
                        ).mappings().one_or_none()
                        if job is None:
                            if int(quota["deficit_counter"]) != 0:
                                await session.execute(
                                    text(
                                        """
                                        UPDATE tenant_admission_quotas
                                        SET deficit_counter = 0, updated_at = clock_timestamp()
                                        WHERE tenant_id = :tid AND resource_pool = :pool
                                        """
                                    ),
                                    {"tid": tid, "pool": resource_pool},
                                )
                            continue

                        new_deficit = int(quota["deficit_counter"]) + int(quota["weight"])
                        if new_deficit < 1:
                            await session.execute(
                                text(
                                    """
                                    UPDATE tenant_admission_quotas
                                    SET deficit_counter = :def, updated_at = clock_timestamp()
                                    WHERE tenant_id = :tid AND resource_pool = :pool
                                    """
                                ),
                                {"tid": tid, "pool": resource_pool, "def": new_deficit},
                            )
                            continue

                        # Atomically admit job: pending_admission -> queued, increment active_slots, emit Outbox
                        await session.execute(
                            text(
                                """
                                UPDATE background_jobs
                                SET status = 'queued',
                                    stage = 'admitted',
                                    version = version + 1,
                                    updated_at = clock_timestamp()
                                WHERE tenant_id = :tid AND id = :jid AND status = 'pending_admission'
                                """
                            ),
                            {"tid": tid, "jid": job["job_id"]},
                        )
                        await session.execute(
                            text(
                                """
                                UPDATE tenant_admission_quotas
                                SET active_slots = active_slots + 1,
                                    deficit_counter = :def,
                                    updated_at = clock_timestamp()
                                WHERE tenant_id = :tid AND resource_pool = :pool
                                """
                            ),
                            {"tid": tid, "pool": resource_pool, "def": new_deficit - 1},
                        )
                        outbox_id = new_uuid7()
                        payload = dict(job["payload_json"] or {})
                        payload.update(
                            {
                                "tenant_id": str(tid),
                                "job_id": str(job["job_id"]),
                                "step_id": str(job["step_id"]),
                                "resource_id": str(job["resource_id"]) if job["resource_id"] else None,
                            }
                        )
                        await session.execute(
                            text(
                                """
                                INSERT INTO outbox_events (
                                    tenant_id, id, event_type, target_queue, payload_json, status
                                )
                                VALUES (:tid, :oid, :etype, :queue, CAST(:payload AS jsonb), 'pending')
                                """
                            ),
                            {
                                "tid": tid,
                                "oid": outbox_id,
                                "etype": f"{job['job_type']}.admitted",
                                "queue": resource_pool,
                                "payload": json.dumps(payload),
                            },
                        )
                        admitted.append(
                            AdmittedJob(
                                tenant_id=tid,
                                job_id=job["job_id"],
                                step_id=job["step_id"],
                                outbox_id=outbox_id,
                                resource_pool=resource_pool,
                            )
                        )
                        global_active += 1
                        made_progress = True

            return admitted
        finally:
            await lock_session.execute(
                text("SELECT pg_advisory_unlock(hashtext(:lock_key))"),
                {"lock_key": f"sp_fair_admission:{resource_pool}"},
            )
