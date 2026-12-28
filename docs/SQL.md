# SQL notes

All timestamps are `TIMESTAMPTZ`. Queries use bound parameters through SQLAlchemy `text()`. The snippets below are the actual patterns used in the codebase.

## 1. Desired-state discrepancy query

Source: `app/repositories/reconcile_repo.py` — `DESIRED_DISCREPANCIES_SQL`.

The query builds the complete expected open set from current tables in one statement:

```sql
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
SELECT e.sku, 'missing_in_store' AS kind,
       jsonb_build_object('erp_stock', e.stock_quantity, 'erp_price_cents', e.price_cents) AS details
FROM erp e
WHERE NOT EXISTS (SELECT 1 FROM store s WHERE s.sku = e.sku)

UNION ALL

SELECT s.sku, 'missing_in_erp',
       jsonb_build_object('store_stock', s.stock_quantity, 'store_price_cents', s.price_cents)
FROM store s
WHERE NOT EXISTS (SELECT 1 FROM erp e WHERE e.sku = s.sku)

UNION ALL

SELECT e.sku, 'price_mismatch',
       jsonb_build_object('erp_price_cents', e.price_cents, 'store_price_cents', s.price_cents,
                          'erp_currency', e.currency, 'store_currency', s.currency)
FROM erp e JOIN store s USING (sku)
WHERE e.price_cents <> s.price_cents OR e.currency <> s.currency

UNION ALL

SELECT e.sku, 'stock_mismatch',
       jsonb_build_object('erp_stock', e.stock_quantity, 'store_stock', s.stock_quantity)
FROM erp e JOIN store s USING (sku)
WHERE e.stock_quantity <> s.stock_quantity

UNION ALL

SELECT e.sku, 'stock_ledger_mismatch',
       jsonb_build_object('erp_stock', e.stock_quantity, 'ledger_stock', l.stock_quantity)
FROM erp e JOIN ledger l USING (sku)
WHERE l.stock_quantity <> e.stock_quantity

ORDER BY kind, sku;
```

Why this shape:

- One consistent snapshot of the desired set per reconciliation run.
- `NOT EXISTS` expresses absence without outer-join null gymnastics.
- `SUM(delta)` over the immutable ledger is the ledger stock; only SKUs with at least one event appear in `ledger`, so products without events are not flagged.
- `jsonb_build_object` gives each discrepancy a typed, queryable, self-describing payload.

### Upsert and resolve lifecycle

Open findings are upserted by the unique `(sku, kind)` constraint:

```sql
INSERT INTO discrepancies (sku, kind, status, details, first_detected_at, last_detected_at, resolved_at)
VALUES (:sku, :kind, 'open', CAST(:details AS jsonb), now(), now(), NULL)
ON CONFLICT (sku, kind) DO UPDATE
SET status = 'open',
    details = EXCLUDED.details,
    last_detected_at = now(),
    resolved_at = NULL
RETURNING id;
```

Then any previously open row whose id is not in the returned/upserted id set becomes resolved:

```sql
UPDATE discrepancies
SET status = 'resolved', resolved_at = now()
WHERE status = 'open' AND id NOT IN (<integer ids from the database>);
```

If the desired set is empty, every open row is resolved. This keeps `discrepancies` as a deterministic projection of accepted source state.

## 2. Sync run counters and audit

`sync_runs` keeps `received_count`, `accepted_count`, `unchanged_count`, `rejected_count`, `ignored_count` and `open_discrepancies`. Domain invariant for completed runs:

```text
received = accepted + unchanged + rejected + ignored
```

`sync_errors` has `row_number`, `sku`, `code`, `message`, `severity` (`error`/`warning`) and `raw_data JSONB`. `GET /reports/sync-runs/{id}` returns them in order.

## 3. Stock ledger report with a window function

Source: `app/repositories/reports_repo.py` — `stock_ledger_report`.

```sql
WITH totals AS (
    SELECT sku, SUM(delta)::bigint AS ledger_stock, COUNT(*)::integer AS movement_count
    FROM stock_events
    GROUP BY sku
),
latest AS (
    SELECT event_id, sku, delta, occurred_at,
           ROW_NUMBER() OVER (
               PARTITION BY sku
               ORDER BY occurred_at DESC, event_id DESC
           ) AS position
    FROM stock_events
)
SELECT p.sku, p.name, p.stock_quantity AS erp_stock,
       t.ledger_stock,
       t.ledger_stock - p.stock_quantity AS difference,
       COALESCE(t.movement_count, 0) AS movement_count,
       l.occurred_at AS last_movement_at,
       l.delta AS last_delta,
       l.event_id AS last_event_id
FROM products p
LEFT JOIN totals t ON t.sku = p.sku
LEFT JOIN latest l ON l.sku = p.sku AND l.position = 1
ORDER BY p.sku
LIMIT :limit OFFSET :offset;
```

- `totals` aggregates the immutable ledger per SKU.
- `latest` ranks events per SKU with deterministic tie-breaking (`occurred_at DESC, event_id DESC`); the outer join keeps only `position = 1`.
- Products with no movements still appear, with `ledger_stock`/`difference`/last-event fields `NULL`.
- `mismatches_only=true` adds `WHERE t.ledger_stock IS NOT NULL AND t.ledger_stock <> p.stock_quantity`.

## 4. Concurrency and idempotency SQL

Per-source serialization at transaction scope:

```sql
SELECT pg_advisory_xact_lock(hashtext(:source_code)::bigint);
```

Row lock before comparing/updating a source record:

```sql
SELECT source_code, sku, name, price_cents, currency, stock_quantity, source_updated_at
FROM source_records
WHERE source_code = :source_code AND sku = :sku
FOR UPDATE;
```

Idempotent stock event insert:

```sql
INSERT INTO stock_events (event_id, sku, delta, occurred_at, ingested_at, sync_run_id)
VALUES (:event_id, :sku, :delta, :occurred_at, now(), :run_id)
ON CONFLICT (event_id) DO NOTHING
RETURNING event_id;
```

If no row is returned, the service loads the existing event and compares `(sku, delta, occurred_at)` to distinguish an exact replay (`unchanged`) from a conflicting reuse of `event_id` (`rejected`).

## 5. Constraints and indexes

- Unique indexes: `products(sku)`, `stock_events(event_id)`, `discrepancies(sku, kind)`, `source_records(source_code, sku)`.
- Foreign keys from runs/records/events/errors to their owners; `ON DELETE CASCADE` only for `sync_errors` (children of a run). Catalogue/source rows use `RESTRICT`.
- Check constraints: non-negative price/stock, currency pattern `^[A-Z]{3}$`, non-zero stock delta, allowed enum-like values for source kinds/formats, run status, severity, discrepancy kind/status.
- Supporting indexes: `source_records(sku, source_code)`, `stock_events(sku, occurred_at)`, `sync_runs(source_code, id)`, `sync_errors(sync_run_id)`, `discrepancies(status, kind)`.

At demo scale PostgreSQL will often choose sequential scans; the indexes target the access paths used by history, reconciliation and audit queries as data grows.

## 6. Verification queries

Run inside the demo database after `scripts/demo.py`:

```sql
-- Counters invariant for every completed run
SELECT id, source_code, status,
       received_count, accepted_count, unchanged_count, rejected_count, ignored_count,
       (received_count = accepted_count + unchanged_count + rejected_count + ignored_count) AS invariant_ok
FROM sync_runs
ORDER BY id;

-- Open discrepancies by kind
SELECT kind, count(*)
FROM discrepancies
WHERE status = 'open'
GROUP BY kind
ORDER BY kind;

-- Last events per SKU
SELECT DISTINCT ON (sku) sku, event_id, delta, occurred_at
FROM stock_events
ORDER BY sku, occurred_at DESC, event_id DESC;
```

Connect with:

```bash
docker compose exec db psql -U sync -d sync_reconcile
```
