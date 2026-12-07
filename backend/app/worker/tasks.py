"""Celery 5 task bindings executing the fenced document parse pipeline (ADR-008)."""

from __future__ import annotations

import asyncio
import socket
import sys
from pathlib import Path
from uuid import UUID

from app.adapters.storage.s3 import build_storage_backend
from app.core.config import Settings
from app.core.db.engine import build_engine, build_session_factory
from app.core.queue.celery_app import celery_app
from app.worker.audit_pipeline import execute_audit_resume_step, execute_audit_run_step
from app.worker.pipeline import execute_parse_step


def _load_worker_settings() -> Settings:
    root_env = Path(__file__).resolve().parents[3] / ".env"
    if root_env.exists():
        return Settings(_env_file=root_env)
    return Settings()


def _run_async(coro):
    if sys.platform == "win32":
        return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(coro)


@celery_app.task(name="supplierpilot.parse_document", bind=True)
def parse_document_task(self, tenant_id: str, step_id: str) -> dict:
    """Celery task entrypoint for `parsing` queue."""
    settings = _load_worker_settings()
    lease_owner = f"celery:{socket.gethostname()}:{self.request.id or 'local'}"

    async def _run() -> dict:
        engine = build_engine(settings.app_db_url, pool_size=2, max_overflow=2)
        factory = build_session_factory(engine)
        storage = build_storage_backend(settings)
        try:
            return await execute_parse_step(
                factory,
                storage,
                tenant_id=UUID(tenant_id),
                step_id=UUID(step_id),
                lease_owner=lease_owner,
                redis_url=settings.redis_url,
                enable_ocr=settings.enable_ocr,
            )
        finally:
            await engine.dispose()

    return _run_async(_run())


@celery_app.task(name="supplierpilot.run_audit", bind=True)
def run_audit_task(self, tenant_id: str, step_id: str) -> dict:
    """Celery task entrypoint for `audit` queue (LangGraph initial execution up to HITL interrupt)."""
    settings = _load_worker_settings()
    lease_owner = f"celery:{socket.gethostname()}:{self.request.id or 'local'}"

    async def _run() -> dict:
        engine = build_engine(settings.app_db_url, pool_size=2, max_overflow=2)
        auth_engine = build_engine(settings.auth_db_url, pool_size=1, max_overflow=1) if settings.sp_auth_password else None
        factory = build_session_factory(engine)
        auth_factory = build_session_factory(auth_engine) if auth_engine is not None else None
        storage = build_storage_backend(settings)
        try:
            return await execute_audit_run_step(
                factory,
                storage,
                settings,
                tenant_id=UUID(tenant_id),
                step_id=UUID(step_id),
                lease_owner=lease_owner,
                auth_session_factory=auth_factory,
            )
        finally:
            await engine.dispose()
            if auth_engine is not None:
                await auth_engine.dispose()

    return _run_async(_run())


@celery_app.task(name="supplierpilot.resume_audit", bind=True)
def resume_audit_task(self, tenant_id: str, step_id: str) -> dict:
    """Celery task entrypoint for fenced LangGraph HITL resume."""
    settings = _load_worker_settings()
    lease_owner = f"celery:{socket.gethostname()}:{self.request.id or 'local'}"

    async def _run() -> dict:
        engine = build_engine(settings.app_db_url, pool_size=2, max_overflow=2)
        auth_engine = build_engine(settings.auth_db_url, pool_size=1, max_overflow=1) if settings.sp_auth_password else None
        auth_factory = build_session_factory(auth_engine) if auth_engine is not None else None
        factory = build_session_factory(engine)
        storage = build_storage_backend(settings)
        try:
            return await execute_audit_resume_step(
                factory,
                storage,
                settings,
                tenant_id=UUID(tenant_id),
                step_id=UUID(step_id),
                lease_owner=lease_owner,
                auth_session_factory=auth_factory,
            )
        finally:
            await engine.dispose()
            if auth_engine is not None:
                await auth_engine.dispose()

    return _run_async(_run())
