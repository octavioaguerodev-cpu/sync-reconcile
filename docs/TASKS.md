# MVP task breakdown

This file tracks the small tasks used to build the Sync Reconcile MVP.

## Completed

- [x] **01 — Repository scaffold**
  - `pyproject.toml`, package layout, `.env.example`, `.gitignore`, `.dockerignore`.
  - Application settings and SQLAlchemy session factory.
- [x] **02 — PostgreSQL schema and migration**
  - Alembic environment and `0001_initial_schema`.
  - `sources`, `sync_runs`, `products`, `source_records`, `stock_events`, `sync_errors`, `discrepancies`.
  - Reference rows for `erp`, `store`, `warehouse`.
- [x] **03 — Feed decoding and validation**
  - CSV/JSON decoding with consistent row numbers.
  - SKU, name, money-to-cents, currency, stock, timestamps and event delta validation.
  - Audit issue model and batch-level deduplication/conflict handling.
- [x] **04 — Idempotent persistence layer**
  - Source-record lookup with `FOR UPDATE`.
  - Newer/accepted, identical/unchanged, older/ignored and equal-timestamp conflict paths.
  - Canonical product upsert only from the authoritative source.
  - Stock event insert with `ON CONFLICT (event_id) DO NOTHING`.
- [x] **05 — Sync orchestration**
  - Per-source advisory lock, one transaction for data + issues + reconciliation + counters.
  - Run failure handling and counters invariant.
- [x] **06 — Desired-state reconciliation**
  - Single CTE + `UNION ALL` query producing five discrepancy kinds.
  - Upsert open findings, resolve no-longer-open findings, count open items.
- [x] **07 — Read/reporting endpoints**
  - Products, product history, discrepancies, sync runs, run detail, summary and stock ledger report.
  - Window function report and parameterized filters/pagination.
- [x] **08 — Demo dataset and client**
  - Intentional ERP/store/warehouse errors, stale replay and idempotent ERP replay.
  - `scripts/demo.py` with human-readable console output.
- [x] **09 — Tests against real PostgreSQL**
  - Domain unit tests and API integration tests.
  - Idempotency, stale protection, conflict rejection, resolution/reopening, upload limit and error paths.
- [x] **10 — Runtime packaging and CI**
  - Multi-stage-free simple Dockerfile, Docker Compose with PostgreSQL healthcheck and `sync_test`.
  - GitHub Actions with PostgreSQL 16 service, Ruff and pytest.
- [x] **11 — Documentation**
  - English and Spanish README, architecture, data model, SQL notes, API examples, decisions and limitations.
- [x] **12 — Publish and verify**
  - Public repository: <https://github.com/octavioaguerodev-cpu/sync-reconcile>.
  - Pushed `main`; GitHub Actions CI (Ruff + PostgreSQL 16 + pytest) completed successfully on the initial commit.

## Deployment — hosted demo

- [x] **13 — Vercel + Neon deployment**
  - Neon project `sync-reconcile-demo` (`aws-us-east-1`, PostgreSQL 18) provisioned; pooled and direct URLs stored outside Git.
  - `app/config.py` normalizes PostgreSQL URLs to `postgresql+psycopg://`; `app/db.py` uses a small recycled pool with `prepare_threshold=None`.
  - Alembic uses `DATABASE_URL_UNPOOLED` when present (direct connection) and runs outside the function runtime.
  - `POST /sync/{source}` and `POST /admin/demo/reset` protected by `X-API-Key` (`DEMO_ADMIN_KEY`); read endpoints stay public.
  - `scripts/seed_demo.py` resets/reloads the demo state; `scripts/demo.py` accepts `--api-key`.
  - `vercel.json` (`maxDuration: 60`, `excludeFiles`) and `.vercelignore`; production deployed at <https://sync-reconcile.vercel.app>.
  - Verified `/docs`, `/products`, `/discrepancies`, `/reports/summary`, `/reports/stock-ledger`, `/products/{sku}/history`, and `401` for unauthenticated writes.

## Explicitly out of scope for this MVP

- Authentication/authorization and multi-tenancy.
- Async processing/queue for very large uploads.
- Frontend dashboard.
- Configurable reconciliation rules per tenant.
- Currency conversion or accounting logic.
- Automatic mutation of source systems.
