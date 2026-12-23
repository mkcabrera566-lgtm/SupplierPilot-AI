"""Create loopback development settings only on first installation."""

import base64
import secrets
from pathlib import Path


def initialize(root: Path):
    values = {
        "DEPLOY_MODE": "local",
        "POSTGRES_HOST": "127.0.0.1",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "supplierpilot",
        "POSTGRES_USER": "postgres",
        "REDIS_URL": "redis://127.0.0.1:6379/0",
        "STORAGE_BACKEND": "localfs",
        "STORAGE_LOCAL_PATH": "./data/storage",
        "LLM_EGRESS_POLICY": "private_network_only",
        "ENABLE_OCR": "false",
        "ENCRYPTION_MASTER_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
    }
    for key in (
        "POSTGRES_PASSWORD",
        "SP_MIGRATOR_PASSWORD",
        "SP_APP_PASSWORD",
        "SP_AUTH_PASSWORD",
        "JWT_SECRET",
    ):
        values[key] = secrets.token_hex(32)
    with (root / ".env").open("x", encoding="utf8", newline="\n") as stream:
        stream.writelines(f"{key}={value}\n" for key, value in values.items())


if __name__ == "__main__":
    try:
        initialize(Path(__file__).resolve().parents[2])
    except FileExistsError:
        raise SystemExit(
            "Existing .env preserved. Check settings before starting services."
        ) from None
