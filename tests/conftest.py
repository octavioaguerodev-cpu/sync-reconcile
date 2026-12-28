from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = ROOT / "data" / "demo"

TEST_DATABASE_URL = (
    os.environ.get("TEST_DATABASE_URL")
    or os.environ.get("DATABASE_URL")
    or "postgresql+psycopg://sync:sync@localhost:5432/sync_test"
)
if "test" not in TEST_DATABASE_URL.lower():
    raise RuntimeError(
        "Refusing to run destructive tests against a non-test database. "
        "Set TEST_DATABASE_URL to a database whose name contains 'test'."
    )
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["TEST_DATABASE_URL"] = TEST_DATABASE_URL
os.environ.pop("DEMO_ADMIN_KEY", None)
os.environ.pop("DATABASE_URL_UNPOOLED", None)


@pytest.fixture(scope="session")
def engine() -> Engine:
    return create_engine(TEST_DATABASE_URL, pool_pre_ping=True, future=True)


@pytest.fixture(scope="session", autouse=True)
def applied_migrations() -> Iterator[None]:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    command.upgrade(config, "head")
    yield


@pytest.fixture(autouse=True)
def clean_database(engine: Engine, applied_migrations: None) -> Iterator[None]:
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE sync_errors, discrepancies, stock_events, "
                "source_records, products, sync_runs RESTART IDENTITY CASCADE"
            )
        )
    yield


@pytest.fixture
def client() -> Iterator[TestClient]:
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def upload(client: TestClient):
    def _upload(source: str, filename: str, content: bytes | None = None) -> Any:
        if content is None:
            path = DEMO_DIR / filename
            content = path.read_bytes()
        return client.post(
            f"/sync/{source}",
            files={"file": (filename, content, "application/octet-stream")},
        )

    return _upload
