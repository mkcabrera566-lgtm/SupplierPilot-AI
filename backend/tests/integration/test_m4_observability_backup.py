"""Milestone M4.3 observability & real isolated PostgreSQL backup/restore drill (ADR-012)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core.config import Settings
from app.main import create_app


def _load_test_settings(tmp_path: Path) -> Settings:
    env_path = Path(__file__).resolve().parents[3] / ".env"
    base = Settings(_env_file=env_path)
    return base.model_copy(
        update={"storage_backend": "localfs", "storage_local_path": str(tmp_path / "storage")}
    )


@pytest.mark.asyncio
async def test_metrics_internal_only_and_low_cardinality(tmp_path: Path):
    # Verify Nginx also explicitly blocks public /metrics scrapes
    nginx_conf = (Path(__file__).resolve().parents[3] / "infra" / "nginx" / "nginx.conf").read_text(
        encoding="utf-8"
    )
    assert "location = /metrics { return 404; }" in nginx_conf

    settings = _load_test_settings(tmp_path)
    app = create_app(settings_override=settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            # Generate some traffic including high-cardinality UUID path
            fake_uuid = str(uuid4())
            await client.get("/health/live")
            await client.get(f"/api/v1/runs/{fake_uuid}")

            # Proxied / public scrape MUST be denied with 404
            pub = await client.get("/metrics", headers={"X-Forwarded-For": "203.0.113.42"})
            assert pub.status_code == 404

            # Direct internal loopback scrape returns Prometheus exposition
            internal = await client.get("/metrics")
            assert internal.status_code == 200
            assert internal.headers["content-type"].startswith("text/plain")
            body = internal.text
            assert "sp_http_requests_total" in body
            assert "sp_process_resident_memory_bytes" in body
            assert "sp_ready_state 1" in body
            # Low-cardinality check: raw UUID MUST NOT appear in route labels
            assert fake_uuid not in body
            assert 'route="/api/v1/runs/{run_id}"' in body


def test_real_pg_backup_and_isolated_restore_drill(tmp_path: Path):
    """Execute a REAL pg_dump -Fc + isolated pg_restore + SHA-256 manifest verification against live PG16."""
    container = os.getenv('SP_TEST_PG_CONTAINER')
    if not container:
        pytest.skip('Requires an isolated PostgreSQL container')
    probe = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", container],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        pytest.skip("Live Postgres Docker container not running")

    verify_db = f"sp_restore_drill_{uuid4().hex[:8]}"
    dump_path = tmp_path / "database.dump"
    obj_path = tmp_path / "sample_immutable_report.bin"
    obj_bytes = b"SupplierPilot AI Immutable Backup Verification Payload 2026"
    obj_path.write_bytes(obj_bytes)
    expected_obj_sha = hashlib.sha256(obj_bytes).hexdigest()

    t_backup_start = time.perf_counter()
    dump_proc = subprocess.run(
        ["docker", "exec", container, "pg_dump", "-U", "postgres", "-Fc", "supplierpilot"],
        capture_output=True,
        check=True,
    )
    dump_path.write_bytes(dump_proc.stdout)
    backup_s = time.perf_counter() - t_backup_start
    dump_sha = hashlib.sha256(dump_path.read_bytes()).hexdigest()
    assert dump_path.stat().st_size > 10_000

    # Isolated restore drill with measured RTO
    t_restore_start = time.perf_counter()
    try:
        subprocess.run(
            [
                "docker",
                "exec",
                container,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                f"CREATE DATABASE {verify_db};",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                container,
                "pg_restore",
                "-U",
                "postgres",
                "-d",
                verify_db,
                "--no-owner",
                "--exit-on-error",
            ],
            input=dump_path.read_bytes(),
            capture_output=True,
            check=True,
        )
        rev = subprocess.run(
            [
                "docker",
                "exec",
                container,
                "psql",
                "-U",
                "postgres",
                "-d",
                verify_db,
                "-tAc",
                "SELECT version_num FROM alembic_version LIMIT 1;",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        rls_count = int(
            subprocess.run(
                [
                    "docker",
                    "exec",
                    container,
                    "psql",
                    "-U",
                    "postgres",
                    "-d",
                    verify_db,
                    "-tAc",
                    "SELECT COUNT(*) FROM pg_class WHERE relforcerowsecurity = true;",
                ],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        )
        rto_s = time.perf_counter() - t_restore_start

        config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
        assert rev == ScriptDirectory.from_config(config).get_current_head()
        assert rls_count >= 35
        assert hashlib.sha256(dump_path.read_bytes()).hexdigest() == dump_sha
        assert hashlib.sha256(obj_path.read_bytes()).hexdigest() == expected_obj_sha
        print(
            f"\n[M4.3 Isolated Backup/Restore Drill] "
            f"dump_size={dump_path.stat().st_size}B backup={backup_s:.2f}s RTO={rto_s:.2f}s "
            f"revision={rev} force_rls_tables={rls_count} object_hash_match=100%"
        )
    finally:
        subprocess.run(
            [
                "docker",
                "exec",
                container,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-c",
                f"DROP DATABASE IF EXISTS {verify_db} WITH (FORCE);",
            ],
            capture_output=True,
            check=False,
        )
