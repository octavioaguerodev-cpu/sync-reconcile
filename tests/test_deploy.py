from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app
from tests.conftest import DEMO_DIR

ADMIN_KEY = "test-admin-key"


@pytest.fixture
def protected_client() -> Iterator[TestClient]:
    app.dependency_overrides[get_settings] = lambda: Settings(demo_admin_key=ADMIN_KEY)
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def test_settings_normalize_database_urls() -> None:
    settings = Settings(
        database_url="postgresql://user:pass@host:5432/db",
        database_url_unpooled="postgres://user:pass@host:5432/db",
        demo_admin_key="  ",
    )
    assert settings.database_url == "postgresql+psycopg://user:pass@host:5432/db"
    assert settings.migration_database_url == "postgresql+psycopg://user:pass@host:5432/db"
    assert settings.admin_key is None

    pooled_only = Settings(
        database_url="postgresql+psycopg://user:pass@host-pooler:5432/db",
        database_url_unpooled=None,
    )
    assert pooled_only.migration_database_url == pooled_only.database_url


def test_sync_requires_api_key_when_configured(protected_client: TestClient) -> None:
    content = (DEMO_DIR / "erp_snapshot.csv").read_bytes()
    files = {"file": ("erp_snapshot.csv", content, "text/csv")}

    missing = protected_client.post("/sync/erp", files=files)
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "X-API-Key"
    assert missing.json()["detail"] == "Missing or invalid X-API-Key header."

    wrong = protected_client.post("/sync/erp", files=files, headers={"X-API-Key": "wrong"})
    assert wrong.status_code == 401
    assert protected_client.get("/reports/summary").json()["sync_runs"] == 0

    ok = protected_client.post("/sync/erp", files=files, headers={"X-API-Key": ADMIN_KEY})
    assert ok.status_code == 200
    assert ok.json()["accepted_count"] == 5


def test_admin_reset_requires_api_key_and_reloads_demo(protected_client: TestClient) -> None:
    missing = protected_client.post("/admin/demo/reset")
    assert missing.status_code == 401

    reset = protected_client.post("/admin/demo/reset", headers={"X-API-Key": ADMIN_KEY})
    assert reset.status_code == 200
    payload = reset.json()
    assert [run["source_code"] for run in payload["runs"]] == [
        "erp",
        "store",
        "warehouse",
        "erp",
        "erp",
    ]
    summary = payload["summary"]
    assert summary["products"] == 5
    assert summary["stock_events"] == 6
    assert summary["open_discrepancies"] == 5
    assert summary["resolved_discrepancies"] == 4
    assert summary["sync_runs"] == 5

    again = protected_client.post("/admin/demo/reset", headers={"X-API-Key": ADMIN_KEY})
    assert again.status_code == 200
    assert again.json()["summary"]["sync_runs"] == 5
    assert again.json()["summary"]["open_discrepancies"] == 5
    assert protected_client.get("/discrepancies").json()["total"] == 5


def test_write_endpoints_open_when_no_key_is_configured(client: TestClient) -> None:
    content = (DEMO_DIR / "erp_snapshot.csv").read_bytes()
    upload = client.post(
        "/sync/erp",
        files={"file": ("erp_snapshot.csv", content, "text/csv")},
    )
    assert upload.status_code == 200
    reset = client.post("/admin/demo/reset")
    assert reset.status_code == 200
    assert reset.json()["summary"]["open_discrepancies"] == 5
