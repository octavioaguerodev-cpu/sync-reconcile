from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.domain.ingestion import (
    PreparedProduct,
    PreparedStockEvent,
    ProductSnapshot,
    RowIssue,
    SourceSpec,
    StockMovement,
)

ProductApplyOutcome = Literal["accepted", "unchanged", "ignored", "rejected"]
StockApplyOutcome = Literal["accepted", "unchanged", "rejected"]


def get_source(session: Session, code: str) -> SourceSpec | None:
    row = (
        session.execute(
            text(
                """
                SELECT code, name, feed_kind, file_format, is_authoritative
                FROM sources
                WHERE code = :code
                """
            ),
            {"code": code},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return SourceSpec(
        code=row["code"],
        name=row["name"],
        feed_kind=row["feed_kind"],
        file_format=row["file_format"],
        is_authoritative=row["is_authoritative"],
    )


def create_sync_run(session: Session, source_code: str, filename: str | None) -> int:
    row = (
        session.execute(
            text(
                """
                INSERT INTO sync_runs (source_code, filename)
                VALUES (:source_code, :filename)
                RETURNING id
                """
            ),
            {"source_code": source_code, "filename": filename},
        )
        .mappings()
        .one()
    )
    return int(row["id"])


def mark_run_failed(session: Session, run_id: int, message: str) -> None:
    session.execute(
        text(
            """
            UPDATE sync_runs
            SET status = 'failed',
                finished_at = now(),
                error_message = :message
            WHERE id = :run_id
            """
        ),
        {"run_id": run_id, "message": message[:2000]},
    )


def finish_sync_run(
    session: Session,
    run_id: int,
    *,
    status: str,
    received: int,
    accepted: int,
    unchanged: int,
    rejected: int,
    ignored: int,
    open_discrepancies: int,
) -> None:
    session.execute(
        text(
            """
            UPDATE sync_runs
            SET status = :status,
                finished_at = now(),
                received_count = :received,
                accepted_count = :accepted,
                unchanged_count = :unchanged,
                rejected_count = :rejected,
                ignored_count = :ignored,
                open_discrepancies = :open_discrepancies
            WHERE id = :run_id
            """
        ),
        {
            "run_id": run_id,
            "status": status,
            "received": received,
            "accepted": accepted,
            "unchanged": unchanged,
            "rejected": rejected,
            "ignored": ignored,
            "open_discrepancies": open_discrepancies,
        },
    )


def get_sync_run(session: Session, run_id: int) -> dict[str, Any] | None:
    row = (
        session.execute(
            text(
                """
                SELECT id, source_code, status, filename, started_at, finished_at,
                       received_count, accepted_count, unchanged_count, rejected_count,
                       ignored_count, open_discrepancies, error_message
                FROM sync_runs
                WHERE id = :run_id
                """
            ),
            {"run_id": run_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def record_issue(session: Session, run_id: int, issue: RowIssue) -> None:
    raw_json = (
        json.dumps(issue.raw_data, ensure_ascii=False, default=str)
        if issue.raw_data is not None
        else None
    )
    session.execute(
        text(
            """
            INSERT INTO sync_errors
                (sync_run_id, row_number, sku, code, message, severity, raw_data)
            VALUES
                (:sync_run_id, :row_number, :sku, :code, :message, :severity,
                 CAST(:raw_data AS jsonb))
            """
        ),
        {
            "sync_run_id": run_id,
            "row_number": issue.row_number,
            "sku": issue.sku,
            "code": issue.code,
            "message": issue.message,
            "severity": issue.severity,
            "raw_data": raw_json,
        },
    )


def _select_source_record_for_update(
    session: Session, source_code: str, sku: str
) -> dict[str, Any] | None:
    row = (
        session.execute(
            text(
                """
                SELECT source_code, sku, name, price_cents, currency, stock_quantity,
                       source_updated_at
                FROM source_records
                WHERE source_code = :source_code AND sku = :sku
                FOR UPDATE
                """
            ),
            {"source_code": source_code, "sku": sku},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _same_product_values(snapshot: ProductSnapshot, existing: dict[str, Any]) -> bool:
    return (
        snapshot.name == existing["name"]
        and snapshot.price_cents == existing["price_cents"]
        and snapshot.currency == existing["currency"]
        and snapshot.stock_quantity == existing["stock_quantity"]
    )


def _upsert_authoritative_product(
    session: Session, snapshot: ProductSnapshot, run_id: int
) -> None:
    session.execute(
        text(
            """
            INSERT INTO products
                (sku, name, price_cents, currency, stock_quantity,
                 source_updated_at, updated_at, updated_by_run)
            VALUES
                (:sku, :name, :price_cents, :currency, :stock_quantity,
                 :source_updated_at, now(), :run_id)
            ON CONFLICT (sku) DO UPDATE
            SET name = EXCLUDED.name,
                price_cents = EXCLUDED.price_cents,
                currency = EXCLUDED.currency,
                stock_quantity = EXCLUDED.stock_quantity,
                source_updated_at = EXCLUDED.source_updated_at,
                updated_at = now(),
                updated_by_run = EXCLUDED.updated_by_run
            WHERE products.source_updated_at <= EXCLUDED.source_updated_at
            """
        ),
        {
            "sku": snapshot.sku,
            "name": snapshot.name,
            "price_cents": snapshot.price_cents,
            "currency": snapshot.currency,
            "stock_quantity": snapshot.stock_quantity,
            "source_updated_at": snapshot.source_updated_at,
            "run_id": run_id,
        },
    )


def apply_product_snapshot(
    session: Session,
    source: SourceSpec,
    prepared: PreparedProduct,
    run_id: int,
) -> tuple[ProductApplyOutcome, RowIssue | None]:
    """Apply one product snapshot with stale protection and equal-timestamp conflict detection."""
    snapshot = prepared.snapshot
    raw_data = product_raw_data(snapshot)
    existing = _select_source_record_for_update(session, source.code, snapshot.sku)

    if existing is None:
        session.execute(
            text(
                """
                INSERT INTO source_records
                    (source_code, sku, name, price_cents, currency, stock_quantity,
                     source_updated_at, ingested_at, sync_run_id)
                VALUES
                    (:source_code, :sku, :name, :price_cents, :currency, :stock_quantity,
                     :source_updated_at, now(), :run_id)
                """
            ),
            {
                "source_code": source.code,
                "sku": snapshot.sku,
                "name": snapshot.name,
                "price_cents": snapshot.price_cents,
                "currency": snapshot.currency,
                "stock_quantity": snapshot.stock_quantity,
                "source_updated_at": snapshot.source_updated_at,
                "run_id": run_id,
            },
        )
        if source.is_authoritative:
            _upsert_authoritative_product(session, snapshot, run_id)
        return "accepted", None

    existing_updated_at: datetime = existing["source_updated_at"]
    if snapshot.source_updated_at > existing_updated_at:
        session.execute(
            text(
                """
                UPDATE source_records
                SET name = :name,
                    price_cents = :price_cents,
                    currency = :currency,
                    stock_quantity = :stock_quantity,
                    source_updated_at = :source_updated_at,
                    ingested_at = now(),
                    sync_run_id = :run_id
                WHERE source_code = :source_code AND sku = :sku
                """
            ),
            {
                "source_code": source.code,
                "sku": snapshot.sku,
                "name": snapshot.name,
                "price_cents": snapshot.price_cents,
                "currency": snapshot.currency,
                "stock_quantity": snapshot.stock_quantity,
                "source_updated_at": snapshot.source_updated_at,
                "run_id": run_id,
            },
        )
        if source.is_authoritative:
            _upsert_authoritative_product(session, snapshot, run_id)
        return "accepted", None

    if snapshot.source_updated_at == existing_updated_at:
        if _same_product_values(snapshot, existing):
            return "unchanged", None
        return (
            "rejected",
            RowIssue(
                row_number=prepared.row_number,
                sku=snapshot.sku,
                code="timestamp_conflict",
                message=(
                    f"SKU {snapshot.sku} arrived with the same source timestamp as the "
                    "stored record but different values; the stored record was kept."
                ),
                severity="error",
                raw_data=raw_data,
            ),
        )

    return (
        "ignored",
        RowIssue(
            row_number=prepared.row_number,
            sku=snapshot.sku,
            code="stale_record",
            message=(
                f"SKU {snapshot.sku} is older than the stored source record and was ignored."
            ),
            severity="warning",
            raw_data=raw_data,
        ),
    )


def apply_stock_event(
    session: Session,
    prepared: PreparedStockEvent,
    run_id: int,
) -> tuple[StockApplyOutcome, RowIssue | None]:
    movement = prepared.movement
    raw_data = stock_raw_data(movement)

    product_exists = session.execute(
        text("SELECT 1 FROM products WHERE sku = :sku"),
        {"sku": movement.sku},
    ).scalar_one_or_none()
    if product_exists is None:
        return (
            "rejected",
            RowIssue(
                row_number=prepared.row_number,
                sku=movement.sku,
                code="unknown_sku",
                message=(
                    f"Event {movement.event_id} references SKU {movement.sku}, "
                    "which is not in the authoritative catalogue."
                ),
                severity="error",
                raw_data=raw_data,
            ),
        )

    inserted = session.execute(
        text(
            """
            INSERT INTO stock_events
                (event_id, sku, delta, occurred_at, ingested_at, sync_run_id)
            VALUES
                (:event_id, :sku, :delta, :occurred_at, now(), :run_id)
            ON CONFLICT (event_id) DO NOTHING
            RETURNING event_id
            """
        ),
        {
            "event_id": movement.event_id,
            "sku": movement.sku,
            "delta": movement.delta,
            "occurred_at": movement.occurred_at,
            "run_id": run_id,
        },
    ).scalar_one_or_none()
    if inserted is not None:
        return "accepted", None

    existing = (
        session.execute(
            text(
                """
                SELECT sku, delta, occurred_at
                FROM stock_events
                WHERE event_id = :event_id
                """
            ),
            {"event_id": movement.event_id},
        )
        .mappings()
        .one()
    )
    if (
        existing["sku"] == movement.sku
        and existing["delta"] == movement.delta
        and existing["occurred_at"] == movement.occurred_at
    ):
        return "unchanged", None

    return (
        "rejected",
        RowIssue(
            row_number=prepared.row_number,
            sku=movement.sku,
            code="duplicate_event_id_conflict",
            message=(
                f"Event {movement.event_id} already exists with different values; "
                "the stored event was kept."
            ),
            severity="error",
            raw_data=raw_data,
        ),
    )


def product_raw_data(snapshot: ProductSnapshot) -> dict[str, Any]:
    return {
        "sku": snapshot.sku,
        "name": snapshot.name,
        "price_cents": snapshot.price_cents,
        "currency": snapshot.currency,
        "stock_quantity": snapshot.stock_quantity,
        "updated_at": snapshot.source_updated_at.isoformat(),
    }


def stock_raw_data(movement: StockMovement) -> dict[str, Any]:
    return {
        "event_id": movement.event_id,
        "sku": movement.sku,
        "delta": movement.delta,
        "occurred_at": movement.occurred_at.isoformat(),
    }
