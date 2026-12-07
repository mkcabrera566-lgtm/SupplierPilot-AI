"""Lightweight unified DRR Fair Admission + Outbox + Lease Reconciler + Local Worker runner (ADR-008).

In production/SaaS, run with `--dispatch-mode=celery` so Outbox dispatches to dedicated Celery workers
(`worker-ocr`, `worker-indexing`, `worker-audit`).
In local single-node dev on Windows, `--dispatch-mode=inline` runs the exact same DRR scheduler,
Transactional Outbox, lease fencing, and sandboxed subprocess parser in one lightweight daemon.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from app.adapters.storage.s3 import build_storage_backend
from app.core.config import Settings
from app.core.db.engine import build_engine, build_session_factory
from app.core.db.tenant import tenant_transaction
from app.core.queue.celery_app import celery_app
from app.core.queue.leases import reconcile_expired_leases
from app.core.queue.outbox import OutboxRecord, publish_pending_outbox
from app.core.queue.scheduler import admit_fair_batch
from app.worker.audit_pipeline import execute_audit_resume_step, execute_audit_run_step
from app.worker.pipeline import execute_parse_step

logging.basicConfig(level=logging.INFO, format="%(asctime)s [worker-runner] %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def _load_settings() -> Settings:
    root_env = Path(__file__).resolve().parents[3] / ".env"
    if root_env.exists():
        return Settings(_env_file=root_env)
    return Settings()


async def _list_active_tenants(auth_session_factory) -> list[UUID]:
    async with auth_session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT id FROM auth_tenants_directory WHERE status = 'active' ORDER BY created_at ASC")
            )
        ).scalars().all()
        return [UUID(str(r)) for r in rows]


def _is_resume_audit_record(rec: OutboxRecord) -> bool:
    """Dispatch audit resume by durable step_key/job_type on BOTH first delivery and redelivery (Finding #17)."""
    step_key = str(rec.payload.get("step_key") or "")
    job_type = str(rec.payload.get("job_type") or "")
    return (
        step_key == "resume_audit_run"
        or job_type == "audit_run_resume"
        or rec.event_type in ("approval.decision_resume", "audit_run_resume.redelivery")
    )


async def run_loop(dispatch_mode: str = "inline", poll_interval: float = 1.5) -> None:
    settings = _load_settings()
    auth_engine = build_engine(settings.auth_db_url, pool_size=2, max_overflow=2)
    app_engine = build_engine(settings.app_db_url, pool_size=4, max_overflow=2)
    auth_factory = build_session_factory(auth_engine)
    app_factory = build_session_factory(app_engine)
    storage = build_storage_backend(settings)
    lease_owner = f"runner:{socket.gethostname()}:{dispatch_mode}"

    logger.info("Worker runner started (dispatch_mode=%s, poll=%.1fs)", dispatch_mode, poll_interval)
    tick = 0
    try:
        while True:
            tick += 1
            try:
                tenant_ids = await _list_active_tenants(auth_factory)
                if tenant_ids:
                    # 1. Pre-enqueue DRR fair admission across active tenants (parsing + audit pools)
                    for pool_name in ("parsing", "audit"):
                        await admit_fair_batch(
                            app_factory,
                            tenant_ids=tenant_ids,
                            resource_pool=pool_name,
                            global_max_concurrent=4,
                            default_tenant_max_concurrent=2,
                            max_admissions_per_tick=8,
                            cursor_offset=tick,
                        )

                    # 2. Periodic lease & slot reconciler every 5 ticks
                    if tick % 5 == 0:
                        for tid in tenant_ids:
                            async with tenant_transaction(app_factory, tid) as session:
                                await reconcile_expired_leases(session, tenant_id=tid)

                    # 3. Publish pending Outbox events per tenant
                    inline_queue: list[OutboxRecord] = []

                    def _dispatch(rec: OutboxRecord, sink: list[OutboxRecord] = inline_queue) -> None:
                        if dispatch_mode == "celery":
                            if rec.target_queue == "parsing" and rec.payload.get("step_id"):
                                celery_app.send_task(
                                    "supplierpilot.parse_document",
                                    args=[str(rec.tenant_id), str(rec.payload["step_id"])],
                                    queue="parsing",
                                )
                            elif rec.target_queue == "audit" and rec.payload.get("step_id"):
                                task_name = (
                                    "supplierpilot.resume_audit"
                                    if _is_resume_audit_record(rec)
                                    else "supplierpilot.run_audit"
                                )
                                celery_app.send_task(
                                    task_name,
                                    args=[str(rec.tenant_id), str(rec.payload["step_id"])],
                                    queue="audit",
                                )
                        else:
                            sink.append(rec)

                    for tid in tenant_ids:
                        await publish_pending_outbox(
                            app_factory,
                            tenant_id=tid,
                            dispatch_fn=_dispatch,
                            batch_size=10,
                        )

                    # 4. In inline mode (local dev), execute dispatched parse & audit steps via exact same fenced pipelines
                    for rec in inline_queue:
                        step_id_raw = rec.payload.get("step_id")
                        if not step_id_raw:
                            continue
                        if rec.target_queue == "parsing":
                            res = await execute_parse_step(
                                app_factory,
                                storage,
                                tenant_id=rec.tenant_id,
                                step_id=UUID(str(step_id_raw)),
                                lease_owner=lease_owner,
                                redis_url=settings.redis_url,
                                enable_ocr=settings.enable_ocr,
                                use_sandbox=True,
                            )
                            logger.info("Processed parse step %s -> %s", step_id_raw, res.get("outcome"))
                        elif rec.target_queue == "audit":
                            if _is_resume_audit_record(rec):
                                res = await execute_audit_resume_step(
                                    app_factory,
                                    storage,
                                    settings,
                                    tenant_id=rec.tenant_id,
                                    step_id=UUID(str(step_id_raw)),
                                    lease_owner=lease_owner,
                                    auth_session_factory=auth_factory,
                                )
                            else:
                                res = await execute_audit_run_step(
                                    app_factory,
                                    storage,
                                    settings,
                                    tenant_id=rec.tenant_id,
                                    step_id=UUID(str(step_id_raw)),
                                    lease_owner=lease_owner,
                                    auth_session_factory=auth_factory,
                                )
                            logger.info("Processed audit step %s (%s) -> %s", step_id_raw, rec.event_type, res.get("outcome"))
            except Exception:
                logger.exception("Worker loop tick failed")
            await asyncio.sleep(poll_interval)
    finally:
        await auth_engine.dispose()
        await app_engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SupplierPilot DRR Scheduler + Outbox + Worker Runner")
    parser.add_argument("--dispatch-mode", choices=["inline", "celery"], default="inline")
    parser.add_argument("--poll-interval", type=float, default=1.5)
    args = parser.parse_args(argv)

    if sys.platform == "win32":
        asyncio.run(run_loop(args.dispatch_mode, args.poll_interval), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(run_loop(args.dispatch_mode, args.poll_interval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
