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

## 0012 — No authentication in the MVP

**Decision:** no auth, users or permissions yet; this is explicitly documented as a limitation.

**Why:** keeps the MVP focused on data correctness. The API must not be exposed publicly as-is; authentication and network controls are first on the hardening roadmap.
