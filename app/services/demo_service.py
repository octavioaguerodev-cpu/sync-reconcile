"""Demo dataset loading and reset used by the protected admin endpoint."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.sync_service import execute_sync

DEMO_FEEDS: tuple[tuple[str, str], ...] = (
    ("erp", "erp_snapshot.csv"),
    ("store", "store_snapshot.json"),
    ("warehouse", "warehouse_movements.csv"),
    ("erp", "erp_stale_update.csv"),
    ("erp", "erp_snapshot.csv"),
)


def demo_dir() -> Path:
    """Locate data/demo both in the repository and inside the Vercel bundle."""
    candidates = (
        Path(__file__).resolve().parents[2] / "data" / "demo",
        Path.cwd() / "data" / "demo",
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("Demo data directory data/demo was not found.")


def reset_demo_data(session: Session) -> None:
    """Remove all domain rows and restart identities (reference sources are kept)."""
    session.execute(
        text(
            "TRUNCATE TABLE sync_errors, discrepancies, stock_events, "
            "source_records, products, sync_runs RESTART IDENTITY CASCADE"
        )
    )
    session.commit()


def load_demo_feeds(session: Session) -> list[dict[str, Any]]:
    """Replay the five demo feeds in order and return their finished sync runs."""
    directory = demo_dir()
    runs: list[dict[str, Any]] = []
    for source_code, filename in DEMO_FEEDS:
        payload = (directory / filename).read_bytes()
        runs.append(execute_sync(session, source_code, filename, payload))
    return runs
