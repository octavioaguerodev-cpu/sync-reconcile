from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


def create_engine_for_url(database_url: str) -> Engine:
    """Build a small, resilient pool suited to serverless and Neon pooled connections.

    Vercel Functions reuse module state on warm instances but can run many
    instances concurrently. Keeping the pool tiny, recycling connections and
    pre-pinging avoids handing out connections that Neon's scale-to-zero closed.
    """
    connect_args: dict[str, Any] = {}
    if database_url.startswith("postgresql+psycopg"):
        # Neon's "-pooler" endpoint is PgBouncer in transaction mode; disabling
        # psycopg's automatic server-side prepared statements keeps it compatible.
        connect_args["prepare_threshold"] = None
    return create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=0,
        pool_recycle=300,
        connect_args=connect_args,
        future=True,
    )


def create_session_factory(database_url: str | None = None) -> sessionmaker[Session]:
    engine = create_engine_for_url(database_url or get_settings().database_url)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


SessionLocal = create_session_factory()


def get_db() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
