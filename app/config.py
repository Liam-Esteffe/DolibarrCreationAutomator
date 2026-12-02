"""Runtime settings. Production refuses the development credentials."""

from cryptography.fernet import Fernet
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    env: str = Field(default="development", alias="DOLI_ENV")
    database_url: str = Field(
        default="postgresql+psycopg://ubuntu@/dolibarr_saas?host=/var/run/postgresql",
        alias="DATABASE_URL",
    )
    admin_token: str = Field(default="dev-admin-token", alias="DOLI_ADMIN_TOKEN")
    operator_token: str = Field(default="dev-operator-token", alias="DOLI_OPERATOR_TOKEN")
    secret_key: str = Field(default="", alias="DOLI_SECRET_KEY")
    embed_worker: bool = Field(default=True, alias="DOLI_EMBED_WORKER")
    data_dir: str = Field(default="var/data", alias="DOLI_DATA_DIR")
    host: str = Field(default="0.0.0.0", alias="DOLI_HOST")
    port: int = Field(default=8000, alias="DOLI_PORT")
    worker_poll_seconds: float = Field(default=0.4, alias="DOLI_WORKER_POLL_SECONDS")

    @model_validator(mode="after")
    def check_secrets(self) -> "Settings":
        placeholder_key = self.secret_key in ("", "REPLACE_ME")
        dev_tokens = self.admin_token.startswith("dev-") or self.operator_token.startswith("dev-")
        if self.env == "production" and (dev_tokens or placeholder_key):
            raise RuntimeError("Refusing to start with development credentials")
        if placeholder_key:
            raise RuntimeError("DOLI_SECRET_KEY is required")
        if self.admin_token == self.operator_token:
            raise RuntimeError("Admin and operator tokens must differ")
        try:
            Fernet(self.secret_key.encode())
        except Exception as exc:
            raise RuntimeError("DOLI_SECRET_KEY must be a Fernet key") from exc
        return self


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
