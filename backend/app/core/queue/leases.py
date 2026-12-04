"""Database-clock job_steps lease/fencing manager, reconciler, and cooperative cancel (ADR-008)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text

from app.core.ids import new_uuid7


@dataclass(frozen=True)
class ClaimedStep:
    step_id: UUID
    job_id: UUID
    step_key: str
    generation: int
    attempt: int
    max_attempts: int
    payload: dict


async def claim_job_step(
    session,
    *,
    tenant_id: UUID,
    step_id: UUID,
    lease_owner: str,
    lease_seconds: int = 120,
) -> ClaimedStep | None:
    """Atomically claim a queued/retryable or lease-expired job_step using PG clock_timestamp().

    Rejects claim if parent job has cancel_requested=true or step exhausted max_attempts.
    """
    row = (
        await session.execute(
            text(
                """
                UPDATE job_steps js
                SET status = 'running',
                    lease_owner = :owner,
                    lease_until = clock_timestamp() + make_interval(secs => :lease_secs),
                    generation = js.generation + 1,
                    attempt = js.attempt + 1,
                    updated_at = clock_timestamp()
                FROM background_jobs bj
                WHERE js.tenant_id = :tid
                  AND js.id = :sid
                  AND bj.tenant_id = js.tenant_id
                  AND bj.id = js.job_id
                  AND bj.cancel_requested = false
                  AND bj.status IN ('queued', 'running')
                  AND js.attempt < js.max_attempts
                  AND (
                      js.status = 'queued'
                      OR (js.status = 'retryable' AND (js.next_attempt_at IS NULL OR js.next_attempt_at <= clock_timestamp()))
                      OR (js.status = 'running' AND js.lease_until IS NOT NULL AND js.lease_until < clock_timestamp())
                  )
                RETURNING js.id, js.job_id, js.step_key, js.generation, js.attempt, js.max_attempts, js.payload_json
                """
            ),
            {"tid": tenant_id, "sid": step_id, "owner": lease_owner, "lease_secs": lease_seconds},
        )
    ).mappings().one_or_none()
    if row is None:
        return None

    await session.execute(
        text(
            """
            UPDATE background_jobs
            SET status = 'running',
                stage = COALESCE(NULLIF(:step_key, ''), stage),
                version = version + 1,
                updated_at = clock_timestamp()
            WHERE tenant_id = :tid
              AND id = :jid
              AND status IN ('queued', 'running')
              AND cancel_requested = false
            """
        ),
        {"tid": tenant_id, "jid": row["job_id"], "step_key": row["step_key"]},
    )
    payload = row["payload_json"] if isinstance(row["payload_json"], dict) else {}
    return ClaimedStep(
        step_id=row["id"],
        job_id=row["job_id"],
        step_key=row["step_key"],
        generation=int(row["generation"]),
        attempt=int(row["attempt"]),
        max_attempts=int(row["max_attempts"]),
        payload=payload,
    )


async def heartbeat_job_step(
    session,
    *,
    tenant_id: UUID,
    step_id: UUID,
    lease_owner: str,
    generation: int,
    lease_seconds: int = 120,
    progress_pct: int | None = None,
    stage: str | None = None,
) -> bool:
    """Renew lease only if worker still holds valid generation and job is not cancelled."""
    updated = await session.scalar(
        text(
            """
            UPDATE job_steps js
            SET lease_until = clock_timestamp() + make_interval(secs => :lease_secs),
                updated_at = clock_timestamp()
            FROM background_jobs bj
            WHERE js.tenant_id = :tid
              AND js.id = :sid
              AND js.status = 'running'
              AND js.lease_owner = :owner
              AND js.generation = :gen
              AND js.lease_until >= clock_timestamp()
              AND bj.tenant_id = js.tenant_id
              AND bj.id = js.job_id
              AND bj.cancel_requested = false
            RETURNING js.job_id
            """
        ),
        {
            "tid": tenant_id,
            "sid": step_id,
            "owner": lease_owner,
            "gen": generation,
            "lease_secs": lease_seconds,
        },
    )
    if updated is None:
        return False

    if progress_pct is not None or stage is not None:
        await session.execute(
            text(
                """
                UPDATE background_jobs
                SET progress_pct = COALESCE(:pct, progress_pct),
                    stage = COALESCE(:stage, stage),
                    version = version + 1,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND id = :jid AND status = 'running'
                """
            ),
            {"tid": tenant_id, "jid": updated, "pct": progress_pct, "stage": stage},
        )
    return True


async def complete_job_step_fenced(
    session,
    *,
    tenant_id: UUID,
    step_id: UUID,
    job_id: UUID,
    lease_owner: str,
    generation: int,
    result_json: dict,
    final_stage: str = "completed",
) -> bool:
    """Atomically commit step + job completion ONLY if fencing token, lease, and cancel state are valid."""
    step_ok = await session.scalar(
        text(
            """
            UPDATE job_steps js
            SET status = 'completed',
                result_json = CAST(:res AS jsonb),
                lease_until = NULL,
                updated_at = clock_timestamp()
            FROM background_jobs bj
            WHERE js.tenant_id = :tid
              AND js.id = :sid
              AND js.job_id = :jid
              AND js.status = 'running'
              AND js.lease_owner = :owner
              AND js.generation = :gen
              AND js.lease_until >= clock_timestamp()
              AND bj.tenant_id = js.tenant_id
              AND bj.id = js.job_id
              AND bj.cancel_requested = false
              AND bj.status = 'running'
            RETURNING js.id
            """
        ),
        {
            "tid": tenant_id,
            "sid": step_id,
            "jid": job_id,
            "owner": lease_owner,
            "gen": generation,
            "res": json.dumps(result_json),
        },
    )
    if step_ok is None:
        return False

    pool = await session.scalar(
        text(
            """
            UPDATE background_jobs
            SET status = 'completed',
                progress_pct = 100,
                stage = :stage,
                version = version + 1,
                updated_at = clock_timestamp()
            WHERE tenant_id = :tid AND id = :jid AND status = 'running' AND cancel_requested = false
            RETURNING resource_pool
            """
        ),
        {"tid": tenant_id, "jid": job_id, "stage": final_stage},
    )
    if pool is None:
        return False

    await _decrement_admission_slot(session, tenant_id=tenant_id, resource_pool=str(pool))
    return True


async def fail_job_step_fenced(
    session,
    *,
    tenant_id: UUID,
    step_id: UUID,
    job_id: UUID,
    lease_owner: str,
    generation: int,
    error_code: str,
    error_detail: str,
    retry_delay_seconds: int = 15,
) -> str | None:
    """Record fenced step failure; transitions to retryable or terminal failed (poison-pill guard)."""
    row = (
        await session.execute(
            text(
                """
                UPDATE job_steps
                SET status = CASE WHEN attempt < max_attempts THEN 'retryable' ELSE 'failed' END,
                    next_attempt_at = CASE
                        WHEN attempt < max_attempts
                        THEN clock_timestamp() + make_interval(secs => :delay_secs * attempt)
                        ELSE NULL
                    END,
                    lease_until = NULL,
                    result_json = CAST(:err_json AS jsonb),
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid
                  AND id = :sid
                  AND job_id = :jid
                  AND status = 'running'
                  AND lease_owner = :owner
                  AND generation = :gen
                RETURNING status, attempt, max_attempts
                """
            ),
            {
                "tid": tenant_id,
                "sid": step_id,
                "jid": job_id,
                "owner": lease_owner,
                "gen": generation,
                "delay_secs": retry_delay_seconds,
                "err_json": json.dumps({"error_code": error_code, "error_detail": error_detail[:500]}),
            },
        )
    ).mappings().one_or_none()
    if row is None:
        return None

    new_status = str(row["status"])
    if new_status == "failed":
        pool = await session.scalar(
            text(
                """
                UPDATE background_jobs
                SET status = 'failed',
                    stage = 'failed',
                    error_code = :code,
                    error_detail = :detail,
                    version = version + 1,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND id = :jid AND status IN ('queued', 'running')
                RETURNING resource_pool
                """
            ),
            {
                "tid": tenant_id,
                "jid": job_id,
                "code": error_code[:64],
                "detail": error_detail[:500],
            },
        )
        if pool:
            await _decrement_admission_slot(session, tenant_id=tenant_id, resource_pool=str(pool))
    else:
        await session.execute(
            text(
                """
                UPDATE background_jobs
                SET stage = 'retrying',
                    error_code = :code,
                    error_detail = :detail,
                    version = version + 1,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND id = :jid AND status = 'running'
                """
            ),
            {
                "tid": tenant_id,
                "jid": job_id,
                "code": error_code[:64],
                "detail": error_detail[:500],
            },
        )
    return new_status


async def request_job_cancel(
    session,
    *,
    tenant_id: UUID,
    job_id: UUID,
) -> dict | None:
    """Cooperative cancellation with atomic terminal race resolution (ADR-008).

    First valid terminal state wins: if job already completed/failed/cancelled, returns existing status.
    """
    row = (
        await session.execute(
            text(
                """
                SELECT id, status, resource_pool, cancel_requested, version
                FROM background_jobs
                WHERE tenant_id = :tid AND id = :jid
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "jid": job_id},
        )
    ).mappings().one_or_none()
    if row is None:
        return None

    current_status = str(row["status"])
    if current_status in ("completed", "failed", "cancelled"):
        return {
            "job_id": row["id"],
            "status": current_status,
            "cancel_requested": bool(row["cancel_requested"]),
            "version": int(row["version"]),
            "already_terminal": True,
        }

    if current_status in ("pending_admission", "queued"):
        updated = (
            await session.execute(
                text(
                    """
                    UPDATE background_jobs
                    SET status = 'cancelled',
                        stage = 'cancelled',
                        cancel_requested = true,
                        version = version + 1,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :jid
                    RETURNING status, cancel_requested, version
                    """
                ),
                {"tid": tenant_id, "jid": job_id},
            )
        ).mappings().one()
        await session.execute(
            text(
                """
                UPDATE job_steps
                SET status = 'cancelled', lease_until = NULL, updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND job_id = :jid AND status IN ('queued', 'retryable')
                """
            ),
            {"tid": tenant_id, "jid": job_id},
        )
        if current_status == "queued":
            await _decrement_admission_slot(
                session, tenant_id=tenant_id, resource_pool=str(row["resource_pool"])
            )
        return {
            "job_id": row["id"],
            "status": str(updated["status"]),
            "cancel_requested": True,
            "version": int(updated["version"]),
            "already_terminal": False,
        }

    # Running job: if no live non-expired running step exists (e.g., step is retryable/queued),
    # finalize directly to cancelled and release slot; otherwise set cancel_requested=true.
    live_running = await session.scalar(
        text(
            """
            SELECT 1 FROM job_steps
            WHERE tenant_id = :tid
              AND job_id = :jid
              AND status = 'running'
              AND (lease_until IS NULL OR lease_until >= clock_timestamp())
            LIMIT 1
            """
        ),
        {"tid": tenant_id, "jid": job_id},
    )
    if not live_running:
        updated = (
            await session.execute(
                text(
                    """
                    UPDATE background_jobs
                    SET status = 'cancelled',
                        stage = 'cancelled',
                        cancel_requested = true,
                        version = version + 1,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :jid
                    RETURNING status, cancel_requested, version
                    """
                ),
                {"tid": tenant_id, "jid": job_id},
            )
        ).mappings().one()
        await session.execute(
            text(
                """
                UPDATE job_steps
                SET status = 'cancelled', lease_until = NULL, next_attempt_at = NULL, updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND job_id = :jid AND status IN ('queued', 'retryable', 'running')
                """
            ),
            {"tid": tenant_id, "jid": job_id},
        )
        await _decrement_admission_slot(
            session, tenant_id=tenant_id, resource_pool=str(row["resource_pool"])
        )
        return {
            "job_id": row["id"],
            "status": str(updated["status"]),
            "cancel_requested": True,
            "version": int(updated["version"]),
            "already_terminal": False,
        }

    updated = (
        await session.execute(
            text(
                """
                UPDATE background_jobs
                SET cancel_requested = true,
                    stage = 'cancelling',
                    version = version + 1,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND id = :jid
                RETURNING status, cancel_requested, version
                """
            ),
            {"tid": tenant_id, "jid": job_id},
        )
    ).mappings().one()
    return {
        "job_id": row["id"],
        "status": str(updated["status"]),
        "cancel_requested": True,
        "version": int(updated["version"]),
        "already_terminal": False,
    }


async def reconcile_expired_leases(
    session,
    *,
    tenant_id: UUID,
    unclaimed_timeout_seconds: int = 120,
) -> dict[str, int]:
    """Scan expired leases, unclaimed queued steps, due retries, and cancelled jobs; isolate poison pills & reconcile slots."""
    requeued = 0
    poisoned = 0
    cancelled_finalized = 0

    # 1. Finalize running/queued jobs whose cancel_requested=true and steps are queued/retryable/expired-running
    cancelled_rows = (
        await session.execute(
            text(
                """
                UPDATE job_steps js
                SET status = 'cancelled', lease_until = NULL, next_attempt_at = NULL, updated_at = clock_timestamp()
                FROM background_jobs bj
                WHERE js.tenant_id = :tid
                  AND bj.tenant_id = js.tenant_id
                  AND bj.id = js.job_id
                  AND bj.cancel_requested = true
                  AND bj.status IN ('queued', 'running')
                  AND (
                      js.status IN ('queued', 'retryable')
                      OR (js.status = 'running' AND (js.lease_until IS NULL OR js.lease_until < clock_timestamp()))
                  )
                RETURNING js.job_id
                """
            ),
            {"tid": tenant_id},
        )
    ).scalars().all()
    for jid in set(cancelled_rows):
        still_running = await session.scalar(
            text(
                """
                SELECT 1 FROM job_steps
                WHERE tenant_id = :tid AND job_id = :jid AND status = 'running'
                LIMIT 1
                """
            ),
            {"tid": tenant_id, "jid": jid},
        )
        if not still_running:
            await session.execute(
                text(
                    """
                    UPDATE background_jobs
                    SET status = 'cancelled', stage = 'cancelled', version = version + 1, updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :jid AND status IN ('queued', 'running')
                    """
                ),
                {"tid": tenant_id, "jid": jid},
            )
            cancelled_finalized += 1

    # 2. Recover expired running steps, due retryable steps, OR unclaimed queued steps past dispatch deadline (ADR-008)
    expired_steps = (
        await session.execute(
            text(
                """
                SELECT js.id, js.job_id, js.step_key, js.status, js.attempt, js.max_attempts,
                       js.payload_json, bj.resource_pool, bj.job_type
                FROM job_steps js
                JOIN background_jobs bj ON bj.tenant_id = js.tenant_id AND bj.id = js.job_id
                WHERE js.tenant_id = :tid
                  AND bj.cancel_requested = false
                  AND bj.status IN ('queued', 'running')
                  AND (
                      (js.status = 'running' AND js.lease_until < clock_timestamp())
                      OR (js.status = 'retryable' AND js.next_attempt_at <= clock_timestamp())
                      OR (
                          js.status = 'queued'
                          AND bj.status = 'queued'
                          AND js.updated_at < clock_timestamp() - make_interval(secs => :unclaimed_secs)
                      )
                  )
                FOR UPDATE OF js SKIP LOCKED
                """
            ),
            {"tid": tenant_id, "unclaimed_secs": unclaimed_timeout_seconds},
        )
    ).mappings().all()

    for step in expired_steps:
        if int(step["attempt"]) >= int(step["max_attempts"]):
            await session.execute(
                text(
                    """
                    UPDATE job_steps
                    SET status = 'failed', lease_until = NULL, updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :sid
                    """
                ),
                {"tid": tenant_id, "sid": step["id"]},
            )
            await session.execute(
                text(
                    """
                    UPDATE background_jobs
                    SET status = 'failed',
                        stage = 'poison_isolated',
                        error_code = 'MAX_ATTEMPTS_EXCEEDED',
                        error_detail = 'Job step reached max_attempts after lease expiry',
                        version = version + 1,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :jid AND status IN ('queued', 'running')
                    """
                ),
                {"tid": tenant_id, "jid": step["job_id"]},
            )
            poisoned += 1
        else:
            await session.execute(
                text(
                    """
                    UPDATE job_steps
                    SET status = 'queued', lease_until = NULL, next_attempt_at = NULL, updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :sid
                    """
                ),
                {"tid": tenant_id, "sid": step["id"]},
            )
            payload = dict(step["payload_json"] or {})
            payload.update(
                {
                    "job_id": str(step["job_id"]),
                    "step_id": str(step["id"]),
                    "job_type": str(step["job_type"]),
                    "step_key": str(step["step_key"]),
                }
            )
            await session.execute(
                text(
                    """
                    INSERT INTO outbox_events (tenant_id, id, event_type, target_queue, payload_json, status)
                    VALUES (:tid, :oid, :etype, :queue, CAST(:payload AS jsonb), 'pending')
                    """
                ),
                {
                    "tid": tenant_id,
                    "oid": new_uuid7(),
                    "etype": f"{step['job_type']}.redelivery",
                    "queue": step["resource_pool"],
                    "payload": json.dumps(payload),
                },
            )
            requeued += 1

    # 3. Reconcile tenant_admission_quotas.active_slots from authoritative live jobs
    await session.execute(
        text(
            """
            UPDATE tenant_admission_quotas q
            SET active_slots = COALESCE(live.cnt, 0),
                updated_at = clock_timestamp()
            FROM (
                SELECT q2.tenant_id, q2.resource_pool,
                       COUNT(bj.id)::integer AS cnt
                FROM tenant_admission_quotas q2
                LEFT JOIN background_jobs bj
                  ON bj.tenant_id = q2.tenant_id
                 AND bj.resource_pool = q2.resource_pool
                 AND bj.status IN ('queued', 'running')
                WHERE q2.tenant_id = :tid
                GROUP BY q2.tenant_id, q2.resource_pool
            ) live
            WHERE q.tenant_id = live.tenant_id
              AND q.resource_pool = live.resource_pool
              AND q.active_slots <> live.cnt
            """
        ),
        {"tid": tenant_id},
    )

    return {
        "requeued": requeued,
        "poisoned": poisoned,
        "cancelled_finalized": cancelled_finalized,
    }


async def _decrement_admission_slot(session, *, tenant_id: UUID, resource_pool: str) -> None:
    await session.execute(
        text(
            """
            UPDATE tenant_admission_quotas
            SET active_slots = GREATEST(active_slots - 1, 0),
                updated_at = clock_timestamp()
            WHERE tenant_id = :tid AND resource_pool = :pool
            """
        ),
        {"tid": tenant_id, "pool": resource_pool},
    )
