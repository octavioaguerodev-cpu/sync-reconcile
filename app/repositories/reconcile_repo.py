"""Set-based reconciliation queries.

The desired-state query is a single PostgreSQL statement using CTEs and
JSONB so the whole discrepancy snapshot is computed consistently.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

DESIRED_DISCREPANCIES_SQL = """
WITH erp AS (
    SELECT sku, name, price_cents, currency, stock_quantity
    FROM products
),
store AS (
    SELECT sku, name, price_cents, currency, stock_quantity
    FROM source_records
    WHERE source_code = 'store'
),
ledger AS (
    SELECT sku, SUM(delta)::bigint AS stock_quantity
    FROM stock_events
    GROUP BY sku
)
SELECT
    e.sku,
    'missing_in_store'::text AS kind,
    jsonb_build_object(
        'erp_stock', e.stock_quantity,
        'erp_price_cents', e.price_cents
    ) AS details
FROM erp e
WHERE NOT EXISTS (SELECT 1 FROM store s WHERE s.sku = e.sku)

UNION ALL

SELECT
    s.sku,
    'missing_in_erp'::text AS kind,
    jsonb_build_object(
        'store_stock', s.stock_quantity,
        'store_price_cents', s.price_cents
    ) AS details
FROM store s
WHERE NOT EXISTS (SELECT 1 FROM erp e WHERE e.sku = s.sku)

UNION ALL

SELECT
    e.sku,
    'price_mismatch'::text AS kind,
    jsonb_build_object(
        'erp_price_cents', e.price_cents,
        'store_price_cents', s.price_cents,
        'erp_currency', e.currency,
        'store_currency', s.currency
    ) AS details
FROM erp e
JOIN store s USING (sku)
WHERE e.price_cents <> s.price_cents OR e.currency <> s.currency

UNION ALL

SELECT
    e.sku,
    'stock_mismatch'::text AS kind,
    jsonb_build_object(
        'erp_stock', e.stock_quantity,
        'store_stock', s.stock_quantity
    ) AS details
FROM erp e
JOIN store s USING (sku)
WHERE e.stock_quantity <> s.stock_quantity

UNION ALL

SELECT
    e.sku,
    'stock_ledger_mismatch'::text AS kind,
    jsonb_build_object(
        'erp_stock', e.stock_quantity,
        'ledger_stock', l.stock_quantity
    ) AS details
FROM erp e
JOIN ledger l USING (sku)
WHERE l.stock_quantity <> e.stock_quantity

ORDER BY kind, sku
"""

UPSERT_DISCREPANCY_SQL = """
INSERT INTO discrepancies
    (sku, kind, status, details, first_detected_at, last_detected_at, resolved_at)
VALUES
    (:sku, :kind, 'open', CAST(:details AS jsonb), now(), now(), NULL)
ON CONFLICT (sku, kind) DO UPDATE
SET status = 'open',
    details = EXCLUDED.details,
    last_detected_at = now(),
    resolved_at = NULL
RETURNING id
"""


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        return json.loads(value)
    return {}


def reconcile_database(session: Session) -> int:
    """Recompute open/resolved discrepancies and return the open count.

    Must be called inside the caller's transaction. Upserts open findings and
    marks any previously open finding that is no longer present as resolved.
    """
    desired = session.execute(text(DESIRED_DISCREPANCIES_SQL)).mappings().all()
    open_ids: list[int] = []
    for row in desired:
        details = json.dumps(_as_dict(row["details"]), ensure_ascii=False, sort_keys=True)
        discrepancy_id = session.execute(
            text(UPSERT_DISCREPANCY_SQL),
            {"sku": row["sku"], "kind": row["kind"], "details": details},
        ).scalar_one()
        open_ids.append(int(discrepancy_id))

    if open_ids:
        # ids come from the database as integers; formatting them is safe.
        id_list = ", ".join(str(value) for value in open_ids)
        session.execute(
            text(
                f"""
                UPDATE discrepancies
                SET status = 'resolved',
                    resolved_at = now()
                WHERE status = 'open'
                  AND id NOT IN ({id_list})
                """
            )
        )
    else:
        session.execute(
            text(
                """
                UPDATE discrepancies
                SET status = 'resolved',
                    resolved_at = now()
                WHERE status = 'open'
                """
            )
        )

    count = session.execute(
        text("SELECT count(*) FROM discrepancies WHERE status = 'open'")
    ).scalar_one()
    return int(count)
