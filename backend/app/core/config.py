import base64
import binascii
from typing import Literal
from urllib.parse import quote

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    deploy_mode: Literal["local", "saas", "private"]
    jwt_secret: str
    encryption_master_key: str
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str = "supplierpilot"
    sp_migrator_password: str = ""
    sp_auth_password: str = ""
    sp_app_password: str = ""
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    jwt_issuer: str = "supplierpilot-ai"
    jwt_audience: str = "supplierpilot-api"
    access_token_ttl_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_ttl_days: int = Field(default=7, ge=1, le=30)

    @property
    def allowed_origins_list(self) -> list[str]:
        return [origin.strip().rstrip("/") for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def refresh_cookie_name(self) -> str:
        return "sp_refresh" if self.deploy_mode == "local" else "__Host-sp_refresh"

    @property
    def csrf_cookie_name(self) -> str:
        return "sp_csrf_sid" if self.deploy_mode == "local" else "__Host-sp_csrf_sid"

    @property
    def secure_cookies(self) -> bool:
        return self.deploy_mode != "local"

    def _db_url(self, role: str, password: str) -> str:
        host = f"[{self.postgres_host}]" if ":" in self.postgres_host else self.postgres_host
        return f"postgresql+psycopg://{role}:{quote(password, safe='')}@{host}:{self.postgres_port}/{quote(self.postgres_db, safe='')}"

    @property
    def migrator_db_url(self) -> str:
        return self._db_url("sp_migrator", self.sp_migrator_password)

    @property
    def auth_db_url(self) -> str:
        return self._db_url("sp_auth", self.sp_auth_password)

    @property
    def app_db_url(self) -> str:
        return self._db_url("sp_app", self.sp_app_password)

    redis_url: str = "redis://redis:6379/0"
    storage_backend: Literal["localfs", "s3"] = "localfs"
    storage_local_path: str = "/var/lib/supplierpilot/storage"
    s3_endpoint_url: str | None = None
    s3_bucket: str = "supplierpilot"
    s3_region: str = "us-east-1"
    s3_access_key: str = ""
    s3_secret_key: str = ""
    llm_egress_policy: Literal["private_network_only", "allow_configured"] = "private_network_only"
    enable_ocr: bool = False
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
