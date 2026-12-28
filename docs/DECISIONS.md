# Architecture decisions

Short ADR-style notes for choices that shape the MVP.

## 0001 — PostgreSQL as the only supported database

**Decision:** target PostgreSQL directly and test against PostgreSQL in CI.

**Why:** the project is meant to demonstrate real SQL: `JSONB`, `ON CONFLICT`, CTEs, window functions, advisory locks and `CHECK` constraints. SQLite would hide or distort these features and reduce the value of the portfolio piece.

**Consequence:** contributors need Docker/PostgreSQL to run tests. `tests/conftest.py` refuses to run destructive truncation against a database whose name lacks `test`.

## 0002 — Explicit SQL in repositories, SQLAlchemy for plumbing

**Decision:** use SQLAlchemy 2.x for sessions/engine and declarative metadata, but write the sync/reconciliation/report SQL explicitly with `text()` and bound parameters.

**Why:** the core value is understanding data correctness, locks and queries. Hiding it behind an ORM would make the project less transparent. `app/models.py` keeps a readable schema mirror; Alembic migration remains the executable schema source.

## 0003 — ERP is the single authoritative product source

**Decision:** only the seeded source with `is_authoritative = true` (`erp`) writes the canonical `products` table. Store snapshots and warehouse movements are stored in their own tables and reconciled against it.

**Why:** having two product snapshots fight over one canonical record makes conflict semantics ambiguous. A clear system of record is realistic for an e-commerce setup and keeps reconciliation deterministic.

**Consequence:** the reconciliation query is hardcoded around `erp` and `store`, plus the warehouse ledger. Multi-source authority is a future extension.

## 0004 — Integer cents and `Decimal` parsing

**Decision:** parse prices as `Decimal`, reject more than two decimal places, store `price_cents BIGINT`.

**Why:** avoids binary floating-point rounding and makes equality comparisons between sources exact.

## 0005 — Source timestamp is the stale-write guard

**Decision:** each source record has `source_updated_at`. An incoming record older than the stored one is ignored (`stale_record` warning). Equal timestamp with different values is a `timestamp_conflict` rejection. Only a strictly newer timestamp updates.

**Why:** out-of-order deliveries are normal in integration feeds. Last-arrival-wins would let stale data overwrite fresh data, and accepting equal-timestamp conflicting values would make results arrival-order dependent.

## 0006 — Ambiguous duplicates are rejected, not resolved by guessing

**Decision:** inside one batch, exact duplicate rows are collapsed, but conflicting rows for the same SKU/event cause all rows in that group to be rejected with explicit errors. At the database level, same source/timestamp conflicts and reused stock event IDs with different payloads are also rejected.

**Why:** the project is about data quality and auditability. Choosing one silently hides a data problem. Rejection preserves the previously stored state and forces the operator to investigate.

## 0007 — Immutable stock ledger; reconciliation is observational

**Decision:** stock events are append-only; `stock_ledger_mismatch` reports discrepancies between the ERP snapshot stock and the sum of ledger deltas. Reconciliation never rewrites the ledger or ERP stock.

**Why:** source systems own their data. The service's job is to detect and explain differences, not to invent corrections.

## 0008 — Recompute desired discrepancies after every sync

**Decision:** after each successful batch, execute one desired-state query and upsert/resolve rows in `discrepancies` keyed by `(sku, kind)`.

**Why:** this makes the discrepancy table a deterministic function of current accepted source records, stock events and canonical products. Resolution and reopening happen automatically without event-sourcing complexity.

**Consequence:** the query scans source/stock tables per sync; for very large data sets it would be scoped to affected SKUs or run asynchronously. Indexes are present on the relevant lookup paths; demo data is tiny, so sequential scans are expected.

## 0009 — Per-source advisory lock and row locks

**Decision:** same-source sync transactions take `pg_advisory_xact_lock(hashtext(source_code)::bigint)`, and source-record updates use `SELECT ... FOR UPDATE`.

**Why:** two overlapping syncs for the same ERP feed must not interleave timestamp comparisons and per-record writes. Different sources can still run in parallel. This is lightweight and transactional (lock releases on commit/rollback).

## 0010 — Run row committed before processing; data in one transaction

**Decision:** insert/commit `sync_runs` first, then parse and execute all data writes, issues, reconciliation and final counters in a transaction; on failure rollback data and mark the run `failed` in another transaction.

**Why:** failures remain auditable. Accepted rows, errors and final counters stay consistent because they commit together.

## 0011 — Upload API returns the finished run synchronously

**Decision:** `POST /sync/{source}` accepts a multipart file, processes it, and returns the finished `SyncRunSummary`. Upload limit defaults to 2 MB.

**Why:** simplest useful API for a demo and easy to exercise with Swagger or curl. Production would return 202 + job id and process in a worker.

## 0012 — No authentication in the local MVP (superseded for hosted deploys by 0013)

**Decision:** the original local MVP had no auth, users or permissions; this is documented as a limitation.

**Why:** keeps the MVP focused on data correctness.

## 0013 — Hosted demo on Vercel Functions + Neon Free

**Decision:** deploy the FastAPI app as a single Vercel Function (`app/main.py` → `app`, Python runtime, `maxDuration: 60`) against a Neon Free PostgreSQL project. Runtime uses the pooled `DATABASE_URL`; Alembic migrations run separately against `DATABASE_URL_UNPOOLED`. `DEMO_ADMIN_KEY` protects `POST /sync/{source}` and `POST /admin/demo/reset` through an `X-API-Key` header; read endpoints stay public. `POST /admin/demo/reset` truncates domain tables and replays the bundled `data/demo` feeds so the hosted demo can be restored to a known state at any time.

**Why:** Vercel Hobby + Neon Free cost $0, need no card, do not pause the Neon project for inactivity, and give a public Swagger UI for the portfolio. A tiny pool (`pool_size=2`, `max_overflow=0`, `pool_recycle=300`, `pool_pre_ping=True`, `prepare_threshold=None`) fits serverless instances and Neon's PgBouncer transaction pooler. A single shared API key is enough to stop anonymous writes without building a user system the MVP does not need.

**Consequence:** leaving `DEMO_ADMIN_KEY` unset keeps write endpoints open for local development. There are still no users, roles or multi-tenant isolation, and the app runs synchronously inside one function invocation. The Neon project, Vercel project and credentials live outside the repository (`.env.deploy.local`, ignored by Git).
