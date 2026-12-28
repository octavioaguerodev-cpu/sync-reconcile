# API reference

Base URL in local Compose: `http://localhost:8000` (or `http://localhost:$API_PORT` if remapped).
Hosted demo base URL: `https://sync-reconcile.vercel.app`.

Interactive OpenAPI docs: `/docs` · ReDoc: `/redoc` · Schema: `/openapi.json`.

All request/response bodies are JSON unless stated otherwise. Datetimes are ISO-8601 UTC. Error responses use `{"detail": "..."}`.

> **Auth:** when `DEMO_ADMIN_KEY` is configured (the hosted demo sets it), `POST /sync/{source}` and `POST /admin/demo/reset` require the header `X-API-Key: <key>`. A missing or wrong key returns `401` with `WWW-Authenticate: X-API-Key`. Read endpoints and Swagger stay public. When `DEMO_ADMIN_KEY` is empty (default local development), write endpoints are open.

## `GET /`

```json
{
  "name": "Sync Reconcile",
  "version": "0.1.0",
  "docs": "/docs",
  "health": "/health"
}
```

## `GET /health`

Checks database connectivity with `SELECT 1`.

```json
{"status": "ok", "database": "ok"}
```

Returns `503` if PostgreSQL cannot be reached.

## `POST /sync/{source}`

Multipart upload with field name `file`.

- `source` must be one of the seeded codes: `erp`, `store`, `warehouse`.
- `erp` and `warehouse` expect CSV (`Content-Type` is not enforced; decoding is based on source metadata).
- `store` expects JSON.
- Max upload size: `MAX_UPLOAD_BYTES` (default `2,000,000`).

```bash
# Local (no key configured)
curl -F "file=@data/demo/erp_snapshot.csv" http://localhost:8000/sync/erp

# Hosted demo (key configured)
curl -H "X-API-Key: $DEMO_ADMIN_KEY" \
  -F "file=@data/demo/warehouse_movements.csv" \
  https://sync-reconcile.vercel.app/sync/warehouse
```

Response `200` — finished sync run:

```json
{
  "id": 1,
  "source_code": "erp",
  "status": "completed_with_errors",
  "filename": "erp_snapshot.csv",
  "started_at": "2026-12-28T19:41:43.000000Z",
  "finished_at": "2026-12-28T19:41:43.020000Z",
  "received_count": 8,
  "accepted_count": 5,
  "unchanged_count": 0,
  "rejected_count": 3,
  "ignored_count": 0,
  "open_discrepancies": 5,
  "error_message": null
}
```

Statuses:

- `completed` — no rejected rows.
- `completed_with_errors` — at least one row rejected; accepted rows committed.
- `running` / `failed` — visible on run listing/detail when a run did not finish or was rolled back.

Error responses:

| HTTP | When |
|---|---|
| `401` | `DEMO_ADMIN_KEY` is configured and `X-API-Key` is missing or wrong |
| `404` | Unknown `source` |
| `413` | File exceeds upload limit |
| `422` | Fatal payload error (empty file, invalid UTF-8/JSON, missing CSV columns or wrong JSON shape). A `failed` run is still recorded. |
| `500` | Unexpected processing/DB error; transaction rolled back and run marked `failed` |

Example CSV row error (from `erp_snapshot.csv`):

- row 7 `LUB-002`: `invalid_price` (`price` negative)
- rows 8–9 `FRENO-002`: `duplicate_sku_conflict` (two different values in the same batch)

Use `/reports/sync-runs/{id}` to inspect row-level issues.

## `POST /admin/demo/reset`

Resets the database to the documented initial demo state: truncates `sync_errors`, `discrepancies`, `stock_events`, `source_records`, `products` and `sync_runs` (`RESTART IDENTITY`, keeping the `sources` reference rows) and replays the five demo feeds in order through the normal sync pipeline.

- Requires `X-API-Key` when `DEMO_ADMIN_KEY` is configured (`401` otherwise).
- Reads `data/demo/*` from the app bundle, so it works on the hosted Vercel demo.
- Safe to call repeatedly: IDs restart and the resulting state is always identical.

```bash
curl -X POST -H "X-API-Key: $DEMO_ADMIN_KEY" \
  https://sync-reconcile.vercel.app/admin/demo/reset
```

Response `200`:

```json
{
  "runs": ["...five SyncRunSummary objects, same shape as POST /sync/{source}..."],
  "summary": {
    "products": 5,
    "sources": 3,
    "stock_events": 6,
    "sync_runs": 5,
    "open_discrepancies": 5,
    "resolved_discrepancies": 4,
    "open_by_kind": ["...five kinds with count 1 each..."],
    "latest_sync_run": {"...": "SyncRunSummary"}
  }
}
```

Convenience client: `python scripts/seed_demo.py --base-url https://sync-reconcile.vercel.app` (uses `DEMO_ADMIN_KEY` from the environment).

## `GET /products`

Query params: `limit` (1–200, default 50), `offset` (≥0, default 0).

```json
{
  "items": [
    {
      "sku": "FILTRO-001",
      "name": "Filtro de aire premium",
      "price_cents": 1599900,
      "currency": "ARS",
      "stock_quantity": 24,
      "source_updated_at": "2026-12-20T10:00:00Z",
      "updated_at": "2026-12-28T19:41:43.000000Z"
    }
  ],
  "total": 5,
  "limit": 50,
  "offset": 0
}
```

## `GET /products/{sku}/history`

`sku` is trimmed/uppercased. Returns `404` if no canonical product exists.

```json
{
  "product": { "...": "same shape as ProductOut" },
  "source_records": [
    {
      "source_code": "erp",
      "sku": "FILTRO-002",
      "name": "Filtro de aceite sintético",
      "price_cents": 1245050,
      "currency": "ARS",
      "stock_quantity": 10,
      "source_updated_at": "2026-12-20T10:05:00Z",
      "ingested_at": "2026-12-28T19:41:43.000000Z",
      "sync_run_id": 1
    }
  ],
  "stock_events": [
    {
      "event_id": "MOV-003",
      "sku": "FILTRO-002",
      "delta": 12,
      "occurred_at": "2026-12-19T09:00:00Z",
      "ingested_at": "2026-12-28T19:41:43.000000Z",
      "sync_run_id": 3
    }
  ],
  "discrepancies": [
    {
      "id": 3,
      "sku": "FILTRO-002",
      "kind": "price_mismatch",
      "status": "open",
      "details": {
        "erp_price_cents": 1245050,
        "store_price_cents": 1290000,
        "erp_currency": "ARS",
        "store_currency": "ARS"
      },
      "first_detected_at": "2026-12-28T19:41:43.000000Z",
      "last_detected_at": "2026-12-28T19:41:43.000000Z",
      "resolved_at": null
    }
  ]
}
```

History includes resolved discrepancies too; this is useful for audit. `stock_events` is limited to the latest 50 ordered by `occurred_at DESC, event_id DESC`.

## `GET /discrepancies`

Query params:

- `status`: `open` (default), `resolved` or `all`.
- `kind`: optional, one of the five kinds.
- `limit` (1–200, default 50), `offset` (≥0, default 0).

```bash
curl "http://localhost:8000/discrepancies?status=open&kind=price_mismatch"
```

Response:

```json
{
  "items": [
    {
      "id": 5,
      "sku": "FILTRO-002",
      "kind": "price_mismatch",
      "status": "open",
      "details": {
        "erp_currency": "ARS",
        "erp_price_cents": 1245050,
        "store_currency": "ARS",
        "store_price_cents": 1290000
      },
      "first_detected_at": "2026-12-28T19:41:43.000000Z",
      "last_detected_at": "2026-12-28T19:41:43.000000Z",
      "resolved_at": null
    }
  ],
  "total": 1,
  "limit": 50,
  "offset": 0
}
```

## `GET /reports/sync-runs`

Paginated runs, newest first (`limit`, `offset`). Each item has the same shape as the `POST /sync/{source}` response.

## `GET /reports/sync-runs/{run_id}`

Returns run + issues. `404` if the run does not exist.

```json
{
  "run": { "...": "SyncRunSummary" },
  "issues": [
    {
      "id": 1,
      "sync_run_id": 1,
      "row_number": 7,
      "sku": "LUB-002",
      "code": "invalid_price",
      "message": "price must be a finite non-negative number.",
      "severity": "error",
      "raw_data": {
        "sku": "LUB-002",
        "name": "Aceite 10W-40 4L",
        "price": "-100.00",
        "currency": "ARS",
        "stock": "12",
        "updated_at": "2026-12-20T10:25:00Z"
      },
      "created_at": "2026-12-28T19:41:43.000000Z"
    }
  ],
  "total_issues": 3
}
```

`issues` returns up to 200 rows ordered by id; `total_issues` is the full count.

## `GET /reports/summary`

```json
{
  "products": 5,
  "sources": 3,
  "stock_events": 6,
  "sync_runs": 5,
  "open_discrepancies": 5,
  "resolved_discrepancies": 4,
  "open_by_kind": [
    {"kind": "missing_in_erp", "count": 1},
    {"kind": "missing_in_store", "count": 1},
    {"kind": "price_mismatch", "count": 1},
    {"kind": "stock_ledger_mismatch", "count": 1},
    {"kind": "stock_mismatch", "count": 1}
  ],
  "latest_sync_run": { "...": "SyncRunSummary or null" }
}
```

## `GET /reports/stock-ledger`

Query params: `mismatches_only` (bool, default false), `limit` (1–200, default 50), `offset` (≥0, default 0).

```json
{
  "items": [
    {
      "sku": "FILTRO-002",
      "name": "Filtro de aceite sintético",
      "erp_stock": 10,
      "ledger_stock": 12,
      "difference": 2,
      "movement_count": 1,
      "last_movement_at": "2026-12-19T09:00:00Z",
      "last_delta": 12,
      "last_event_id": "MOV-003"
    }
  ],
  "limit": 50,
  "offset": 0
}
```

Products without stock events have `ledger_stock`, `difference` and last-event fields set to `null`, and are excluded when `mismatches_only=true`.

## Error and validation semantics summary

| Situation | Behavior |
|---|---|
| Invalid row field | Row rejected, `sync_errors` row (`severity=error`), run `completed_with_errors` if accepted rows exist |
| Conflicting duplicate SKU/event in a batch | Whole group rejected, one error per row |
| Exact duplicate row in a batch | Extra row collapsed, counted `ignored`, warning issue |
| Older source record | Ignored, warning `stale_record`; stored state unchanged |
| Same source timestamp, different values | Rejected, error `timestamp_conflict` |
| Stock event exact replay | Counted `unchanged` |
| Stock event id reused with different data | Rejected, error `duplicate_event_id_conflict` |
| Stock event for SKU absent from ERP catalogue | Rejected, error `unknown_sku` |
| Fatal parse/schema error | HTTP 422, run recorded as `failed` |
| Unknown source | HTTP 404 |
| Upload too large | HTTP 413; no run created |
| Unknown SKU history/run id | HTTP 404 |
| Invalid query enum/limit | HTTP 422 |
