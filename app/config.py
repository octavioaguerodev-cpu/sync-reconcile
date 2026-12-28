from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from the environment and optional .env file."""

    app_name: str = "Sync Reconcile"
    database_url: str = Field(
        default="postgresql+psycopg://sync:sync@localhost:5432/sync_reconcile",
        description="SQLAlchemy URL for PostgreSQL.",
    )
    max_upload_bytes: int = Field(default=2_000_000, ge=1024)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
