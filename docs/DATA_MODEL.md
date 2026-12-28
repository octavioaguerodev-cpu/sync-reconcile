# Data model

PostgreSQL is the only supported database. The migration `migrations/versions/0001_initial_schema.py` is the source of truth for the schema; `app/models.py` mirrors it declaratively for reference and tooling.

## Entity-relationship diagram

```mermaid
erDiagram
    SOURCES ||--o{ SYNC_RUNS : "runs"
    SOURCES ||--o{ SOURCE_RECORDS : "owns"
    SYNC_RUNS ||--o{ SOURCE_RECORDS : "accepted via"
    SYNC_RUNS ||--o{ STOCK_EVENTS : "ingested via"
    SYNC_RUNS ||--o{ SYNC_ERRORS : "logs"
    SYNC_RUNS ||--o{ PRODUCTS : "updates"
    PRODUCTS ||--o{ STOCK_EVENTS : "receives"
    PRODUCTS ||--o{ SOURCE_RECORDS : "sku (logical, not FK)"

    SOURCES {
        varchar code PK
        text name
        varchar feed_kind "product_snapshot | stock_ledger"
        varchar file_format "csv | json"
        boolean is_authoritative
    }

    SYNC_RUNS {
        bigserial id PK
        varchar source_code FK
        varchar status "running | completed | completed_with_errors | failed"
        text filename
        timestamptz started_at
        timestamptz finished_at
        int received_count
        int accepted_count
        int unchanged_count
        int rejected_count
        int ignored_count
        int open_discrepancies
        text error_message
    }

    PRODUCTS {
        varchar sku PK
        text name
        bigint price_cents
        char currency
        int stock_quantity
        timestamptz source_updated_at
        timestamptz updated_at
        bigint updated_by_run FK
    }

    SOURCE_RECORDS {
        varchar source_code PK, FK
        varchar sku PK
        text name
        bigint price_cents
        char currency
        int stock_quantity
        timestamptz source_updated_at
        timestamptz ingested_at
        bigint sync_run_id FK
    }

    STOCK_EVENTS {
        varchar event_id PK
        varchar sku FK
        int delta "not zero"
        timestamptz occurred_at
        timestamptz ingested_at
        bigint sync_run_id FK
    }

    SYNC_ERRORS {
        bigserial id PK
        bigint sync_run_id FK
        int row_number
        varchar sku
        varchar code
        text message
        varchar severity "error | warning"
        jsonb raw_data
        timestamptz created_at
    }

    DISCREPANCIES {
        bigserial id PK
        varchar sku
        varchar kind
        varchar status "open | resolved"
        jsonb details
        timestamptz first_detected_at
        timestamptz last_detected_at
        timestamptz resolved_at
    }
```

`discrepancies` is deliberately not foreign-keyed to `products`: `missing_in_erp` can reference a SKU that exists only in the store source.

## Seeded sources

The migration inserts:

| code | name | feed_kind | file_format | is_authoritative |
|---|---|---|---|---|
| `erp` | ERP catalogue | `product_snapshot` | `csv` | `true` |
| `store` | Storefront catalogue | `product_snapshot` | `json` | `false` |
| `warehouse` | Warehouse stock ledger | `stock_ledger` | `csv` | `false` |

## Constraints and indexes

- `products`: checks on non-negative price/stock, three-letter currency; `source_updated_at` used for monotonic catalogue writes.
- `source_records`: composite PK `(source_code, sku)`, FK to `sources` and `sync_runs`, same value checks as products, index `(sku, source_code)`.
- `stock_events`: PK `event_id`, FK to authoritative `products(sku)`, index `(sku, occurred_at)` for history and latest-event lookups.
- `sync_runs`: status check, index `(source_code, id)` for per-source run history.
- `sync_errors`: severity check, index on `sync_run_id`.
- `discrepancies`: `UNIQUE (sku, kind)`, kind/status checks, index `(status, kind)`.

## Data semantics

- **Money:** always integer cents (`price_cents`). Parsing uses `Decimal` and rejects more than two decimal places. No floating-point arithmetic in the money path.
- **Timestamps:** `TIMESTAMPTZ`; incoming naive timestamps are interpreted as UTC by the domain layer.
- **SKU:** normalized uppercase in the domain layer before any DB write.
- **Stock:** non-negative integer in product snapshots. Stock ledger deltas are non-zero integers; ledger totals can be negative in theory if events subtract more than added, but only products with non-negative ERP stock are accepted.
- **Audit:** `sync_errors.raw_data` stores parsed raw row data as JSONB; `message`, `code`, `severity` and row number make each issue inspectable.
- **Currency:** stored as uppercase ISO-like 3 letters; no conversion between currencies is performed.

## Migrations

```bash
alembic upgrade head
alembic downgrade 0001
alembic history
```

The migration is idempotent only through Alembic's revision tracking; create a fresh database with `alembic upgrade head`.
