import base64
import binascii
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    deploy_mode: Literal["local", "saas", "private"]
    jwt_secret: str
    encryption_master_key: str
    redis_url: str = "redis://redis:6379/0"
    storage_backend: Literal["localfs", "s3"] = "localfs"
    storage_local_path: str = "/var/lib/supplierpilot/storage"
    llm_egress_policy: Literal["private_network_only", "allow_configured"] = "private_network_only"
    max_upload_size_mb: int = Field(default=50, gt=0)
    metrics_port: int = Field(default=9100, ge=1, le=65535)

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: str) -> str:
        if len(value.encode()) < 32 or "replace" in value.lower():
            raise ValueError("JWT_SECRET must be at least 32 bytes and not a placeholder")
        return value

    @field_validator("encryption_master_key")
    @classmethod
    def validate_master_key(cls, value: str) -> str:
        try:
            decoded = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("ENCRYPTION_MASTER_KEY must be base64 of 32 bytes") from exc
        if len(decoded) != 32 or len(set(decoded)) < 2:
            raise ValueError("ENCRYPTION_MASTER_KEY must be base64 of 32 random bytes")
        return value
