# Architecture

## Overview

Sync Reconcile is a synchronous FastAPI service backed by PostgreSQL. It ingests three feeds and exposes canonical catalogue, stock and audit views.

```mermaid
flowchart TB
    subgraph Feeds
        ERP[ERP CSV snapshot]
        STORE[Store JSON snapshot]
        WH[Warehouse CSV ledger]
    end

    subgraph API["FastAPI process"]
        UPLOAD["POST /sync/{source}\nUploadFile + size limit"]
        DECODE["decode_payload\nCSV / JSON"]
        VALIDATE["validate_*_batch\nrow validation + in-batch dedupe"]
        ORCH["execute_sync\nrun lifecycle"]
        REPORTS["Read/report routes"]
    end

    subgraph PG["PostgreSQL 16"]
        SR[(source_records)]
        PR[(products)]
        SE[(stock_events)]
        RUN[(sync_runs)]
        ERR[(sync_errors)]
        DISC[(discrepancies)]
    end

    ERP --> UPLOAD
    STORE --> UPLOAD
    WH --> UPLOAD
    UPLOAD --> DECODE --> VALIDATE --> ORCH
    ORCH -->|transaction + advisory lock| SR
    ORCH --> PR
    ORCH --> SE
    ORCH --> ERR
    ORCH -->|desired-state reconcile| DISC
    ORCH --> RUN
    SR -->|read for reconciliation| DISC
    PR -->|read for reconciliation| DISC
    SE -->|read for reconciliation| DISC
    REPORTS --> PG
```

## Components

| Module | Responsibility |
|---|---|
| `app/main.py` | HTTP routes, dependency injection, exception handlers, response models |
| `app/domain/ingestion.py` | Pure decoding, validation, normalization and within-batch duplicate resolution |
| `app/services/sync_service.py` | Orchestration of run creation, processing transaction, reconciliation, finalization and failure handling |
| `app/repositories/sync_repo.py` | Explicit SQL for sources, runs, source records, products, stock events and issues |
| `app/repositories/reconcile_repo.py` | Desired-state CTE and discrepancy upsert/resolve |
| `app/repositories/reports_repo.py` | Read queries, aggregation and window-function report |
| `app/models.py` | Declarative metadata mirroring the migration schema (reference/documentation) |
| `app/schemas.py` | Pydantic API contracts |
| `migrations/` | Alembic migration and seed reference sources |

## Sync lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant S as sync_service
    participant D as PostgreSQL

    C->>A: POST /sync/erp (multipart file)
    A->>A: read upload with max size + 1
    A->>S: execute_sync(source, filename, bytes)
    S->>D: INSERT sync_runs (status=running); COMMIT
    S->>S: decode + validate batch (pure)
    alt fatal payload error
        S->>D: UPDATE sync_runs SET status=failed; COMMIT
        S-->>A: PayloadError
        A-->>C: 422 detail
    else batch parsed
        S->>D: BEGIN; pg_advisory_xact_lock(source)
        S->>D: record batch issues (sync_errors)
        loop prepared records/events
            S->>D: SELECT existing ... FOR UPDATE / upsert
            S->>D: INSERT product or stock event if accepted
            S->>D: record runtime issue if ignored/rejected
        end
        S->>D: reconcile_database()
        S->>D: UPDATE sync_runs final counters/status; COMMIT
        S-->>A: finished run
        A-->>C: 200 SyncRunSummary
    end
```

## Transaction and failure model

1. **Run row is created and committed first** so even a fatal decode/processing error leaves an auditable `sync_runs` row.
2. **Parsing and validation happen before the write transaction** (after source lookup and run creation). They are pure and can fail without touching catalogue data.
3. **One write transaction covers:** advisory lock, issue logging, source-record/product/stock writes, runtime issue logging, reconciliation and final run counters.
4. **Failure paths:**
   - Row-level validation errors do not abort the transaction. They are recorded in `sync_errors`, counted as `rejected`, and the run finishes `completed_with_errors` if accepted rows exist.
   - Exact duplicate rows inside a batch are collapsed and counted as `ignored`.
   - Stale source records and exact duplicate batch rows are recorded as warnings.
   - Conflicting duplicate groups are entirely rejected.
   - A fatal payload error (bad encoding, invalid JSON, missing headers) after run creation marks the run `failed`.
   - An unexpected exception during the write transaction rolls back all data/issues/counter changes; a separate transaction marks the run `failed` with the exception summary and re-raises (HTTP 500).
5. **Concurrency:** Same-source writers serialize with `pg_advisory_xact_lock(hashtext(source_code)::bigint)`. Different sources can proceed concurrently. Per-record `SELECT ... FOR UPDATE` protects source-record updates.

## Idempotency and stale protection

### Product snapshots

Identity is `(source_code, sku)`. For each prepared record:

| Stored record | Incoming record | Outcome |
|---|---|---|
| none | valid | insert `source_records`; if authoritative, upsert `products` → `accepted` |
| exists, older timestamp | valid | update source record; if authoritative, upsert product → `accepted` |
| exists, same timestamp, same values | valid | `unchanged` |
| exists, same timestamp, different values | valid | `rejected` + `timestamp_conflict` issue |
| exists, newer timestamp | valid | `ignored` + `stale_record` warning |

Only the source with `is_authoritative = TRUE` (`erp`) writes `products`. Store records never become canonical products.

### Stock ledger

Identity is `event_id` (primary key). For each prepared event:

1. Check the SKU exists in canonical `products`; otherwise reject as `unknown_sku`.
2. `INSERT ... ON CONFLICT (event_id) DO NOTHING RETURNING event_id`.
3. If inserted → `accepted`.
4. If conflict, select stored event: identical `(sku, delta, occurred_at)` → `unchanged`; otherwise `rejected` with `duplicate_event_id_conflict`.

Events are immutable and append-only.

### Within-batch duplicates

For a product batch, valid rows are grouped by normalized SKU. For a stock batch, valid rows are grouped by `event_id`.

- Exact duplicates: first row is kept, extra rows are counted as `ignored` and logged as `duplicate_row_in_batch` / `duplicate_event_in_batch` warnings.
- Conflicting duplicate groups: every row in the group is rejected and logged as an error; no value from the group is applied.

## Reconciliation

`reconcile_database(session)` runs in the same transaction after every sync:

1. Execute one `WITH erp AS (...), store AS (...), ledger AS (...)` query with five `UNION ALL` branches.
2. Upsert each desired finding on `(sku, kind)` with `status='open'`, updating details and `last_detected_at`, clearing `resolved_at`.
3. Resolve open findings whose ids were not returned by the upsert (condition disappeared).
4. Return the total count of open discrepancies, which is stored on the sync run.

Consequences:

- Syncs are repeatable and keep at most one row per `(sku, kind)`.
- A resolved discrepancy keeps its `first_detected_at`; if it reopens, `status` becomes `open` and `resolved_at` is cleared.
- Only the latest accepted snapshot per source participates; source history before the latest accepted row is not stored.

## Query and reporting layer

- `products`, `source_records` and `stock_events` are queried with bounded `limit`/`offset` pagination.
- `discrepancies` supports status (`open`, `resolved`, `all`) and kind filters with parameterized SQL and separate count queries.
- `stock_ledger_report` uses an aggregate CTE plus a window function (`ROW_NUMBER`) to attach the most recent event to each product; `mismatches_only` filters to products with events whose ledger sum differs from ERP stock.
- `summary` combines scalar subqueries, a grouped open-by-kind query and the latest run.

## Input and security posture (MVP)

- Uploads are read into memory up to `MAX_UPLOAD_BYTES + 1` and rejected with 413 if too large; default 2 MB.
- No client filename or input is used as a filesystem path; the filename is stored as text for audit only.
- All SQL uses bound parameters (`text()` + `:param`); the only dynamically formatted SQL fragments are fixed allow-listed conditions and integer ids returned from the database.
- No secrets are stored in the database or demo files.
- **No authentication/authorization:** deployment should sit behind a trusted network/auth gateway. This is a documented MVP limitation.

## Known limitations

- Synchronous processing and whole-file buffering.
- Single-tenant, no roles/API keys.
- One hardcoded authoritative source and fixed reconciliation rules.
- No cap on number of parsed rows other than upload byte size; a production version needs row limits and async workers.
- Error details include normalized raw row payloads (useful for operators; could contain product data, so protect API access).
- No historical revisions of accepted source snapshots beyond `sync_errors` and the current `source_records` row.
