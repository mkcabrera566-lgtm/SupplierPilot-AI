"""Celery 5 application factory configured per ADR-008."""

from __future__ import annotations

import os

from celery import Celery


def build_celery_app(broker_url: str | None = None) -> Celery:
    url = broker_url or os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0")
    app = Celery("supplierpilot", broker=url, backend=url)
    app.conf.update(
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        task_ignore_result=True,
        result_expires=300,
        timezone="UTC",
        enable_utc=True,
        task_acks_late=True,
        task_reject_on_worker_lost=False,  # DB lease reconciler handles redelivery safely (ADR-008)
        worker_prefetch_multiplier=1,
        broker_transport_options={"visibility_timeout": 1200},
        task_default_queue="default",
        task_routes={
            "supplierpilot.parse_document": {"queue": "parsing"},
            "supplierpilot.index_document": {"queue": "indexing"},
            "supplierpilot.run_audit": {"queue": "audit"},
        },
    )
    return app


celery_app = build_celery_app()
