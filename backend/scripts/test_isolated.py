"""Run migrations and pytest against disposable loopback-only services."""

import base64
import os
import secrets
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[2]


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def main():
    env = os.environ.copy()
    env.update(
        DEPLOY_MODE="local",
        POSTGRES_DB="supplierpilot",
        POSTGRES_HOST="127.0.0.1",
        JWT_SECRET=secrets.token_hex(32),
        ENABLE_OCR="false",
        STORAGE_BACKEND="localfs",
        LLM_EGRESS_POLICY="private_network_only",
        ENCRYPTION_MASTER_KEY=base64.b64encode(secrets.token_bytes(32)).decode(),
    )
    pg_vars = [
        "POSTGRES_DB",
        "POSTGRES_PASSWORD",
        "SP_MIGRATOR_PASSWORD",
        "SP_AUTH_PASSWORD",
        "SP_APP_PASSWORD",
    ]
    for key in pg_vars[1:]:
        env[key] = secrets.token_hex(20)

    with ExitStack() as stack:
        env["STORAGE_LOCAL_PATH"] = stack.enter_context(TemporaryDirectory(prefix="sp-test-"))

        def launch(port, *args):
            cid = subprocess.check_output(
                ["docker", "run", "--rm", "-d", "-p", f"127.0.0.1::{port}", *args],
                text=True,
                env=env,
            ).strip()
            stack.callback(docker, "rm", "-f", cid)
            return cid, docker("port", cid, str(port)).rsplit(":", 1)[1]

        pg, port = launch(
            5432,
            *(arg for key in pg_vars for arg in ("-e", key)),
            "-v",
            f"{ROOT / 'infra/postgres/init'}:/docker-entrypoint-initdb.d:ro",
            "pgvector/pgvector:pg16",
        )
        redis, broker = launch(6379, "redis:7-alpine")
        env.update(
            POSTGRES_PORT=port, REDIS_URL=f"redis://127.0.0.1:{broker}/0", SP_TEST_PG_CONTAINER=pg
        )
        db = f"@127.0.0.1:{port}/supplierpilot"
        env["PILOT_PURGE_TEST_ADMIN_URL"] = "postgresql://postgres:" + env["POSTGRES_PASSWORD"] + db
        env["PILOT_PURGE_TEST_APP_URL"] = (
            "postgresql+psycopg://sp_app:" + env["SP_APP_PASSWORD"] + db
        )
        deadline = monotonic() + 90
        while subprocess.call(
            [
                "docker",
                "exec",
                pg,
                "pg_isready",
                "-q",
                "-h",
                "127.0.0.1",
                "-U",
                "postgres",
                "-d",
                "supplierpilot",
            ]
        ):
            if monotonic() >= deadline:
                raise TimeoutError("PostgreSQL startup timed out")
            sleep(1)
        if docker("exec", redis, "redis-cli", "ping") != "PONG":
            raise RuntimeError("Redis unavailable")
        for args in (["app.core.db.migrate"], ["pytest", "tests", "-q", *sys.argv[1:]]):
            status = subprocess.call([sys.executable, "-m", *args], cwd=ROOT / "backend", env=env)
            if status:
                return status
    return 0


if __name__ == "__main__":
    sys.exit(main())
