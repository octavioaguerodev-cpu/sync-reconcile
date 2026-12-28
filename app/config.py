from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """Ensure SQLAlchemy always uses the psycopg 3 driver for PostgreSQL URLs."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


class Settings(BaseSettings):
    """Runtime configuration loaded from the environment and optional .env file."""

    app_name: str = "Sync Reconcile"
    database_url: str = Field(
        default="postgresql+psycopg://sync:sync@localhost:5432/sync_reconcile",
        description="SQLAlchemy URL for PostgreSQL (pooled Neon URL in production).",
    )
    database_url_unpooled: str | None = Field(
        default=None,
        description="Direct PostgreSQL URL used by Alembic migrations when set.",
    )
    demo_admin_key: str | None = Field(
        default=None,
        description=(
            "API key required in X-API-Key for POST /sync/{source} and /admin/demo/reset. "
            "When unset, write endpoints are open for local development."
        ),
    )
    max_upload_bytes: int = Field(default=2_000_000, ge=1024)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("database_url", "database_url_unpooled")
    @classmethod
    def _normalize_database_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        return normalize_database_url(value)

    @property
    def migration_database_url(self) -> str:
        """Direct connection for schema migrations; falls back to DATABASE_URL."""
        return self.database_url_unpooled or self.database_url

    @property
    def admin_key(self) -> str | None:
        key = (self.demo_admin_key or "").strip()
        return key or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
