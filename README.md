# Sync Reconcile

[![CI](https://github.com/octavioaguerodev-cpu/sync-reconcile/actions/workflows/ci.yml/badge.svg)](https://github.com/octavioaguerodev-cpu/sync-reconcile/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Idempotent product and stock reconciliation service built with Python, FastAPI and PostgreSQL.**

**Live demo:** <https://sync-reconcile.vercel.app> · **Swagger UI:** <https://sync-reconcile.vercel.app/docs> · Deployed on Vercel Functions with Neon PostgreSQL.

> **Resumen en español:** servicio que recibe catálogos de un ERP y de una tienda, más movimientos de stock, los valida, sincroniza de forma idempotente, detecta discrepancias y las expone mediante una API documentada. [Leer README en español](README.es.md).

## Why this project

E-commerce catalogues usually live in more than one place: an ERP is the source of truth, the storefront has its own snapshot, and the warehouse records stock movements. Real feeds contain duplicate SKUs, stale updates, invalid prices, SKUs that exist only in one system and stock that no longer matches the ledger.

Sync Reconcile is a focused MVP that handles those cases explicitly:

- **Idempotent ingestion:** replaying the same feed does not create duplicates or change state.
- **Stale-write protection:** an older record never overwrites a newer source timestamp.
- **Conflict detection:** conflicting duplicate rows inside a batch are rejected instead of picking one silently.
- **Auditable runs:** every upload has row-level counters and persistent issues with row number and reason.
- **Desired-state reconciliation:** discrepancies open automatically, resolve when the condition disappears and reopen if it returns.
- **Explicit PostgreSQL:** CTEs, JSONB, `ON CONFLICT`, row locks and window functions are used directly, not hidden behind an ORM.

This is a portfolio-scale MVP, not a production-ready multi-tenant sync platform. Its limitations are documented below and in [docs/DECISIONS.md](docs/DECISIONS.md).

## Features

- Three seeded sources:
  - `erp` — authoritative product snapshot, **CSV**.
  - `store` — non-authoritative storefront snapshot, **JSON**.
  - `warehouse` — immutable stock movement ledger, **CSV**.
- Strict row validation with stable error codes and row numbers.
- Price parsing with `Decimal` → integer cents (no floats on the money path).
- Source records keyed by `(source_code, sku)` with `source_updated_at` comparison.
- Canonical `products` table updated only by the authoritative source.
- Immutable `stock_events` keyed by `event_id`.
- Desired-state discrepancy query and upsert/resolve lifecycle.
- Pagination, filtering and per-SKU history endpoints.
- Synchronous demo-friendly API with Swagger UI at `/docs`.
- Docker Compose (PostgreSQL + API), Alembic migrations, seed demo data and GitHub Actions CI.

## Architecture

```mermaid
flowchart LR
    ERP["ERP CSV\n(authoritative)"] --> API["FastAPI\nPOST /sync/{source}"]
    STORE["Store JSON\n(non-authoritative)"] --> API
    WH["Warehouse CSV\nstock movements"] --> API

    API --> PARSE["Decode + normalize\n+ row validation"]
    PARSE --> TX["Per-source advisory lock\n+ database transaction"]
    TX --> SR["source_records\n(latest accepted per source)"]
    TX --> PR["products\n(canonical ERP view)"]
    TX --> SE["stock_events\n(immutable ledger)"]
    SR --> REC["Reconciliation CTE\n+ discrepancy upsert/resolve"]
    PR --> REC
    SE --> REC
    REC --> DISC["discrepancies"]
    TX --> RUNS["sync_runs + sync_errors"]
    DISC --> REPORT["Reports API\n/products /discrepancies\n/reports/*"]
```

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/DATA_MODEL.md](docs/DATA_MODEL.md) · [docs/SQL.md](docs/SQL.md).

## Quickstart

Requirements: Docker with Compose v2. Python 3.11+ only for local development, lint and tests.

### Docker Compose

```bash
cp .env.example .env
docker compose up --build -d
```

If port `8000` is already in use:

```powershell
# PowerShell
$env:API_PORT = "8010"
docker compose up --build -d
```

```bash
# macOS / Linux
API_PORT=8010 docker compose up --build -d
```

The API will be at `http://localhost:8000` (or your chosen `API_PORT`). Interactive docs: `/docs`. Health: `/health`.

The `api` service runs `alembic upgrade head` before starting Uvicorn. The database container creates both `sync_reconcile` (demo runtime) and `sync_test` (tests).

### Load the demo

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python scripts/demo.py
# custom port: python scripts/demo.py --base-url http://localhost:8010
```

The demo intentionally contains invalid and inconsistent rows so every reconciliation case is exercised:

| Step | File | Observed result |
|---|---|---|
| ERP snapshot | `data/demo/erp_snapshot.csv` | received 8, accepted 5, rejected 3, ignored 0 |
| Store snapshot | `data/demo/store_snapshot.json` | received 6, accepted 5, rejected 1, ignored 0 |
| Warehouse movements | `data/demo/warehouse_movements.csv` | received 8, accepted 6, rejected 1, ignored 1 |
| Stale ERP record | `data/demo/erp_stale_update.csv` | received 1, accepted 0, ignored 1 |
| ERP replay | `data/demo/erp_snapshot.csv` | received 8, accepted 0, unchanged 5, rejected 3 |

After those five runs, the demo has **5 canonical products**, **6 stock events**, **5 open discrepancies** and **4 resolved discrepancies** (the initial `missing_in_store` findings that were resolved when the store snapshot arrived).

Open discrepancies at the end:

| SKU | Kind | Details |
|---|---|---|
| `EXTRA-001` | `missing_in_erp` | Present in store, absent from ERP |
| `FILTRO-002` | `price_mismatch` | ERP `12450.50` vs store `12900.00` ARS |
| `FILTRO-002` | `stock_ledger_mismatch` | ERP stock `10` vs ledger `12` |
| `FRENO-001` | `stock_mismatch` | ERP stock `8` vs store `7` |
| `SUSP-001` | `missing_in_store` | Present in ERP, absent from store |

### Hosted demo (Vercel + Neon)

The public demo runs the FastAPI app as a Vercel Function (Python runtime, `app/main.py` → `app`) against a Neon Free PostgreSQL project (`sync-reconcile-demo`, `aws-us-east-1`).

- Public URL: <https://sync-reconcile.vercel.app> · Swagger: `/docs`.
- Read endpoints (`/health`, `/products`, `/discrepancies`, `/reports/*`) are public.
- Write endpoints (`POST /sync/{source}` and `POST /admin/demo/reset`) require the `X-API-Key` header when `DEMO_ADMIN_KEY` is configured. If `DEMO_ADMIN_KEY` is empty, write endpoints stay open, which is the default for local development.

Production environment variables (Vercel project `sync-reconcile`, team `octavio-dev1`):

| Variable | Scope | Purpose |
|---|---|---|
| `DATABASE_URL` | Vercel runtime | Neon pooled connection string (`-pooler` host); `postgresql://` URLs are normalized to `postgresql+psycopg://` at startup |
| `DEMO_ADMIN_KEY` | Vercel runtime | Shared secret required in `X-API-Key` for writes |
| `DATABASE_URL_UNPOOLED` | Local/CI only | Neon direct connection used by Alembic migrations; never needed by the runtime function |

Serverless notes:

- `app/db.py` builds one small engine per warm instance: `pool_pre_ping=True`, `pool_size=2`, `max_overflow=0`, `pool_recycle=300`, and psycopg `prepare_threshold=None` so Neon's PgBouncer transaction pooling is compatible.
- Migrations are never run at function startup. Run them once against the direct URL: `alembic upgrade head`.
- `vercel.json` sets `maxDuration: 60` and excludes tests/docs/dev files from the bundle; `data/demo/**` stays bundled so the admin reset endpoint works in production.

Re-seed or reset the hosted demo at any time (truncates domain tables and replays the five demo feeds):

```powershell
$env:DEMO_ADMIN_KEY = "<the configured admin key>"
python scripts/seed_demo.py --base-url https://sync-reconcile.vercel.app
```

Step-by-step upload demo against the hosted API (same admin key required):

```powershell
python scripts/demo.py --base-url https://sync-reconcile.vercel.app --api-key $env:DEMO_ADMIN_KEY
```

### Local development (without the API container)

```bash
docker compose up -d db
python -m venv .venv
# activate the venv, then:
pip install -e ".[dev]"
export DATABASE_URL=postgresql+psycopg://sync:sync@localhost:5432/sync_reconcile
alembic upgrade head
uvicorn app.main:app --reload
```

PowerShell equivalent:

```powershell
docker compose up -d db
.\.venv\Scripts\Activate.ps1
$env:DATABASE_URL = "postgresql+psycopg://sync:sync@localhost:5432/sync_reconcile"
alembic upgrade head
uvicorn app.main:app --reload
```

## Feed formats

### `erp` — product snapshot, CSV (authoritative)

Required header: `sku,name,price,currency,stock,updated_at`

```csv
sku,name,price,currency,stock,updated_at
FILTRO-001,Filtro de aire premium,15999.00,ARS,24,2026-12-20T10:00:00Z
```

- `price` is a non-negative decimal with at most two decimal places; it is stored as integer cents.
- `stock` is a non-negative integer.
- `currency` is a three-letter code (normalized to uppercase).
- `updated_at` is ISO-8601; timestamps without an offset are treated as UTC.
- SKU is trimmed and uppercased, 1–50 characters from letters, digits, `.`, `_`, `-`.

### `store` — product snapshot, JSON (non-authoritative)

Either a JSON array or `{"products": [...]}`:

```json
{
  "products": [
    {
      "sku": "FILTRO-001",
      "name": "Filtro de aire premium",
      "price": "15999.00",
      "currency": "ARS",
      "stock": 24,
      "updated_at": "2026-12-20T11:00:00Z"
    }
  ]
}
```

Store rows are stored in `source_records` and reconciled against the ERP catalogue, but they never overwrite `products`.

### `warehouse` — stock ledger, CSV

Required header: `event_id,sku,delta,occurred_at`

```csv
event_id,sku,delta,occurred_at
MOV-001,FILTRO-001,20,2026-12-19T09:00:00Z
MOV-002,FILTRO-001,-2,2026-12-20T09:00:00Z
```

- `delta` is a non-zero integer.
- `event_id` is the idempotency key.
- An event for a SKU that is not in the authoritative catalogue is rejected (`unknown_sku`).
- Events are immutable; reconciliation reports ledger differences but does not rewrite history.

### Row-level validation codes

`missing_field`, `invalid_sku`, `invalid_name`, `invalid_price`, `invalid_currency`, `invalid_stock`, `invalid_timestamp`, `invalid_event_id`, `invalid_delta`.

Batch-level conflict codes: `duplicate_sku_conflict`, `duplicate_event_id_conflict`. Runtime protection codes: `stale_record`, `timestamp_conflict`, `duplicate_event_id_conflict`, `unknown_sku`, `duplicate_row_in_batch`, `duplicate_event_in_batch`.

## API

Full examples and response schemas: [docs/API.md](docs/API.md). Swagger UI: `/docs`, OpenAPI JSON: `/openapi.json`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | Service name, version and links |
| `GET` | `/health` | Liveness + PostgreSQL check |
| `POST` | `/sync/{source}` | Upload multipart `file` for `erp`, `store` or `warehouse` (`X-API-Key` when configured) |
| `POST` | `/admin/demo/reset` | Reset domain tables and replay the five demo feeds (`X-API-Key` when configured) |
| `GET` | `/products` | Paginated canonical catalogue |
| `GET` | `/products/{sku}/history` | Product + source records + stock events + discrepancy history |
| `GET` | `/discrepancies` | Filter by `status=open|resolved|all`, `kind`, paginate |
| `GET` | `/reports/sync-runs` | Paginated sync runs, newest first |
| `GET` | `/reports/sync-runs/{run_id}` | Run detail + issues/errors |
| `GET` | `/reports/summary` | Counts + open discrepancies by kind + latest run |
| `GET` | `/reports/stock-ledger` | ERP stock vs ledger with last movement (`mismatches_only` filter) |

Example requests:

```bash
curl -F "file=@data/demo/erp_snapshot.csv" http://localhost:8000/sync/erp
curl -F "file=@data/demo/store_snapshot.json" http://localhost:8000/sync/store
curl -F "file=@data/demo/warehouse_movements.csv" http://localhost:8000/sync/warehouse

curl "http://localhost:8000/discrepancies?status=open&kind=price_mismatch"
curl http://localhost:8000/products/FILTRO-002/history
curl "http://localhost:8000/reports/stock-ledger?mismatches_only=true"
```

### Sync run status and counters

| Status | Meaning |
|---|---|
| `running` | Created; processing has not finished |
| `completed` | Applied successfully without rejected rows |
| `completed_with_errors` | Applied with rejected row(s) or conflicts; accepted rows are committed |
| `failed` | Fatal parse/processing error or unexpected exception; data transaction rolled back |

Counters satisfy `received = accepted + unchanged + rejected + ignored` for a finished run (received counts parsed non-empty rows, excluding the CSV header).

| Counter | Meaning |
|---|---|
| `accepted` | New row or a newer row that updated stored state |
| `unchanged` | Same source record/timestamp or an already-stored identical stock event |
| `ignored` | Older/stale record or exact duplicate row inside the same batch |
| `rejected` | Invalid row, conflicting duplicate SKU/event, unknown SKU or equal-timestamp conflict |

## Reconciliation rules

`app/repositories/reconcile_repo.py` computes the full desired discrepancy set in one `WITH ... UNION ALL` query:

| Kind | Condition | `details` |
|---|---|---|
| `missing_in_store` | ERP product has no accepted `store` record | `erp_stock`, `erp_price_cents` |
| `missing_in_erp` | Valid `store` record has no canonical `products` row | `store_stock`, `store_price_cents` |
| `price_mismatch` | ERP vs store price or currency differs | both prices and currencies |
| `stock_mismatch` | ERP vs store stock differs | `erp_stock`, `store_stock` |
| `stock_ledger_mismatch` | Sum of stock events differs from ERP stock (only for SKUs with events) | `erp_stock`, `ledger_stock` |

Discrepancies are upserted by `(sku, kind)`. Previously open discrepancies no longer in the desired set are marked `resolved` with `resolved_at`; if the condition returns, the row is reopened. `first_detected_at` is preserved across reopenings.

## Idempotency, duplicates and stale data

- **Source identity:** `source_records` primary key `(source_code, sku)` and `source_updated_at` per source.
- **Replay:** identical timestamp + identical values → `unchanged`; identical timestamp + different values → rejected as `timestamp_conflict`.
- **Stale writes:** incoming timestamp older than stored → ignored with a `stale_record` warning; stored row is untouched.
- **Within a batch:** exact duplicate rows are collapsed (extra rows counted as `ignored`); conflicting rows for the same SKU/event are all rejected and no value from the conflicting group is applied.
- **Stock events:** primary key `event_id`; exact replay is `unchanged`, reused id with different payload is rejected.
- **Concurrency:** sync transactions for the same source take `pg_advisory_xact_lock(hashtext(source_code))`; different sources are not serialized against each other. Row locks (`SELECT ... FOR UPDATE`) protect source-record updates.
- **Atomicity:** accepted rows, logged issues, reconciliation and final run counters commit in one transaction. A fatal exception rolls them back and marks the run `failed` in a separate transaction.

## SQL and PostgreSQL highlights

- `source_records`, `products`, `stock_events`, `sync_runs`, `sync_errors`, `discrepancies`, `sources` with real constraints (`CHECK`, `UNIQUE`, foreign keys) and targeted indexes.
- `JSONB` for discrepancy details and raw issue payloads.
- `ON CONFLICT` for products, stock events and discrepancy upserts.
- CTE + `UNION ALL` desired-state reconciliation.
- `ROW_NUMBER() OVER (PARTITION BY sku ORDER BY occurred_at DESC, event_id DESC)` plus aggregate CTE for the stock ledger report.
- `pg_advisory_xact_lock` for per-source serialization.

See [docs/SQL.md](docs/SQL.md) for annotated queries, indexes and verification queries.

## Tests and CI

```bash
# PostgreSQL test database must exist (Compose creates it)
export TEST_DATABASE_URL=postgresql+psycopg://sync:sync@localhost:5432/sync_test
pytest --cov=app --cov-report=term-missing
ruff check app scripts tests
```

On PowerShell set `$env:TEST_DATABASE_URL = "postgresql+psycopg://sync:sync@localhost:5432/sync_test"`.

The suite runs against PostgreSQL (not SQLite), applies Alembic migrations, truncates tables between tests and covers:

- CSV/JSON decoding, validation codes and row numbering;
- exact/conflicting duplicates and malformed files;
- first sync, stale timestamp, equal-timestamp conflict, stock replay/conflict;
- resolution and reopening of discrepancies;
- canonical-source protection and unknown-SKU rejection;
- API pagination/filtering, history, summary, stock ledger report, upload limit and error mapping.

At the time of writing: **32 passed, 96% statement coverage** (`app/`).

CI workflow: [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on push/PR with a PostgreSQL 16 service, installs `.[dev]`, runs Ruff, applies/uses Alembic migrations via the test fixture and runs pytest with coverage.

## Project structure

```text
app/
  config.py                  pydantic-settings configuration and DB URL normalization
  db.py                      serverless-friendly SQLAlchemy engine/session
  security.py                X-API-Key dependency for write endpoints
  models.py                  declarative schema reference for the same PostgreSQL tables
  schemas.py                 Pydantic request/response models
  main.py                    FastAPI app and routes
  domain/ingestion.py        pure decoding, normalization and batch validation
  repositories/
    sync_repo.py             SQL for source records, products, stock events, runs, issues
    reconcile_repo.py        desired-state CTE + discrepancy lifecycle
    reports_repo.py          catalogue, history, discrepancies, summary, ledger report
  services/
    sync_service.py          orchestration + transaction/error handling
    demo_service.py          truncate + replay of the demo feeds
migrations/
  env.py                     Alembic environment (prefers DATABASE_URL_UNPOOLED)
  versions/0001_initial_schema.py
data/demo/                   synthetic feeds with intentional error cases
scripts/demo.py              step-by-step end-to-end demo client
scripts/seed_demo.py         resets a deployment via POST /admin/demo/reset
scripts/init-test-db.sql     creates the sync_test database in Docker
tests/                       PostgreSQL integration + domain unit tests
docs/                        architecture, data model, SQL, API, decisions, tasks
Dockerfile / docker-compose.yml
vercel.json / .vercelignore    Vercel Functions configuration
pyproject.toml / alembic.ini / Makefile
```

## Limitations and roadmap

This MVP is intentionally narrow and single-tenant:

- **Single shared API key for writes.** `DEMO_ADMIN_KEY` protects `POST /sync/{source}` and `POST /admin/demo/reset`; there are no users, roles or multi-tenancy yet, and read endpoints/Swagger are public for the portfolio demo. Leaving `DEMO_ADMIN_KEY` unset disables the check for local development.
- **Synchronous, in-memory upload processing.** Fine for small files (2 MB default limit); production would use async jobs/object storage.
- **Single configured authoritative source (`erp`) and fixed reconciliation rules.** The sources table is seeded, but rule selection is deliberately explicit rather than user-configurable.
- **No currency conversion.** Prices are compared only when currency and integer cents are present; mismatched currencies are reported as a price mismatch with both currencies in details.
- **No automatic correction of stock ledger or source data.** Reconciliation is observational; source systems remain the owners of their writes.
- **No web UI.** Swagger UI is the MVP interface.
- **No outbox/metrics/history of every source snapshot** beyond latest accepted source record and audit issues/discrepancies.

Natural next steps: per-user auth and roles, async workers for large feeds, object-storage ingestion, configurable source adapters, alerting/webhooks for new discrepancies, Prometheus metrics, and a small read-only dashboard.

## License

MIT — see [LICENSE](LICENSE).
