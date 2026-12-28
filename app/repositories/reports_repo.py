from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

PRODUCT_COLUMNS = """
    sku, name, price_cents, currency, stock_quantity,
    source_updated_at, updated_at
"""

RUN_COLUMNS = """
    id, source_code, status, filename, started_at, finished_at,
    received_count, accepted_count, unchanged_count, rejected_count,
    ignored_count, open_discrepancies, error_message
"""

DISCREPANCY_COLUMNS = """
    id, sku, kind, status, details, first_detected_at, last_detected_at, resolved_at
"""


def list_products(session: Session, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    items = [
        dict(row)
        for row in session.execute(
            text(f"SELECT {PRODUCT_COLUMNS} FROM products ORDER BY sku LIMIT :limit OFFSET :offset"),
            {"limit": limit, "offset": offset},
        )
        .mappings()
        .all()
    ]
    total = int(session.execute(text("SELECT count(*) FROM products")).scalar_one())
    return items, total


def get_product_history(session: Session, sku: str) -> dict[str, Any] | None:
    product = (
        session.execute(
            text(f"SELECT {PRODUCT_COLUMNS} FROM products WHERE sku = :sku"),
            {"sku": sku},
        )
        .mappings()
        .first()
    )
    if product is None:
        return None

    source_records = [
        dict(row)
        for row in session.execute(
            text(
                """
                SELECT source_code, sku, name, price_cents, currency, stock_quantity,
                       source_updated_at, ingested_at, sync_run_id
                FROM source_records
                WHERE sku = :sku
                ORDER BY source_code
                """
            ),
            {"sku": sku},
        )
        .mappings()
        .all()
    ]
    stock_events = [
        dict(row)
        for row in session.execute(
            text(
                """
                SELECT event_id, sku, delta, occurred_at, ingested_at, sync_run_id
                FROM stock_events
                WHERE sku = :sku
                ORDER BY occurred_at DESC, event_id DESC
                LIMIT 50
                """
            ),
            {"sku": sku},
        )
        .mappings()
        .all()
    ]
    discrepancies = [
        dict(row)
        for row in session.execute(
            text(
                f"""
                SELECT {DISCREPANCY_COLUMNS}
                FROM discrepancies
                WHERE sku = :sku
                ORDER BY kind
                """
            ),
            {"sku": sku},
        )
        .mappings()
        .all()
    ]
    return {
        "product": dict(product),
        "source_records": source_records,
        "stock_events": stock_events,
        "discrepancies": discrepancies,
    }


def list_discrepancies(
    session: Session,
    *,
    status: str,
    kind: str | None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    filters: list[str] = []
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if status != "all":
        filters.append("status = :status")
        params["status"] = status
    if kind:
        filters.append("kind = :kind")
        params["kind"] = kind
    where = f"WHERE {' AND '.join(filters)}" if filters else ""
    items = [
        dict(row)
        for row in session.execute(
            text(
                f"""
                SELECT {DISCREPANCY_COLUMNS}
                FROM discrepancies
                {where}
                ORDER BY last_detected_at DESC, sku, kind
                LIMIT :limit OFFSET :offset
                """
            ),
            params,
        )
        .mappings()
        .all()
    ]
    total = int(
        session.execute(text(f"SELECT count(*) FROM discrepancies {where}"), params).scalar_one()
    )
    return items, total


def list_sync_runs(session: Session, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    items = [
        dict(row)
        for row in session.execute(
            text(f"SELECT {RUN_COLUMNS} FROM sync_runs ORDER BY id DESC LIMIT :limit OFFSET :offset"),
            {"limit": limit, "offset": offset},
        )
        .mappings()
        .all()
    ]
    total = int(session.execute(text("SELECT count(*) FROM sync_runs")).scalar_one())
    return items, total


def list_sync_run_issues(
    session: Session, run_id: int, limit: int = 200
) -> tuple[list[dict[str, Any]], int]:
    items = [
        dict(row)
        for row in session.execute(
            text(
                """
                SELECT id, sync_run_id, row_number, sku, code, message, severity,
                       raw_data, created_at
                FROM sync_errors
                WHERE sync_run_id = :run_id
                ORDER BY id
                LIMIT :limit
                """
            ),
            {"run_id": run_id, "limit": limit},
        )
        .mappings()
        .all()
    ]
    total = int(
        session.execute(
            text("SELECT count(*) FROM sync_errors WHERE sync_run_id = :run_id"),
            {"run_id": run_id},
        ).scalar_one()
    )
    return items, total


def get_summary(session: Session) -> dict[str, Any]:
    totals = (
        session.execute(
            text(
                """
                SELECT
                    (SELECT count(*) FROM products) AS products,
                    (SELECT count(*) FROM sources) AS sources,
                    (SELECT count(*) FROM stock_events) AS stock_events,
                    (SELECT count(*) FROM sync_runs) AS sync_runs,
                    (SELECT count(*) FROM discrepancies WHERE status = 'open') AS open_discrepancies,
                    (SELECT count(*) FROM discrepancies WHERE status = 'resolved') AS resolved_discrepancies
                """
            )
        )
        .mappings()
        .one()
    )
    by_kind = [
        {"kind": row["kind"], "count": int(row["count"])}
        for row in session.execute(
            text(
                """
                SELECT kind, count(*) AS count
                FROM discrepancies
                WHERE status = 'open'
                GROUP BY kind
                ORDER BY kind
                """
            )
        )
        .mappings()
        .all()
    ]
    latest_run = (
        session.execute(
            text(f"SELECT {RUN_COLUMNS} FROM sync_runs ORDER BY id DESC LIMIT 1")
        )
        .mappings()
        .first()
    )
    return {
        **dict(totals),
        "open_by_kind": by_kind,
        "latest_sync_run": dict(latest_run) if latest_run else None,
    }


def stock_ledger_report(
    session: Session,
    *,
    limit: int,
    offset: int,
    mismatches_only: bool,
) -> list[dict[str, Any]]:
    mismatch_filter = (
        "WHERE t.ledger_stock IS NOT NULL AND t.ledger_stock <> p.stock_quantity"
        if mismatches_only
        else ""
    )
    sql = f"""
        WITH totals AS (
            SELECT sku, SUM(delta)::bigint AS ledger_stock, COUNT(*)::integer AS movement_count
            FROM stock_events
            GROUP BY sku
        ),
        latest AS (
            SELECT
                event_id,
                sku,
                delta,
                occurred_at,
                ROW_NUMBER() OVER (
                    PARTITION BY sku
                    ORDER BY occurred_at DESC, event_id DESC
                ) AS position
            FROM stock_events
        )
        SELECT
            p.sku,
            p.name,
            p.stock_quantity AS erp_stock,
            t.ledger_stock,
            t.ledger_stock - p.stock_quantity AS difference,
            COALESCE(t.movement_count, 0) AS movement_count,
            l.occurred_at AS last_movement_at,
            l.delta AS last_delta,
            l.event_id AS last_event_id
        FROM products p
        LEFT JOIN totals t ON t.sku = p.sku
        LEFT JOIN latest l ON l.sku = p.sku AND l.position = 1
        {mismatch_filter}
        ORDER BY p.sku
        LIMIT :limit OFFSET :offset
    """
    return [
        dict(row)
        for row in session.execute(text(sql), {"limit": limit, "offset": offset}).mappings().all()
    ]
