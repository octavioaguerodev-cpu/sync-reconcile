from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HealthOut(ApiModel):
    status: str
    database: str


class SyncRunSummary(ApiModel):
    id: int
    source_code: str
    status: str
    filename: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    received_count: int
    accepted_count: int
    unchanged_count: int
    rejected_count: int
    ignored_count: int
    open_discrepancies: int
    error_message: str | None = None


class SyncIssueOut(ApiModel):
    id: int
    sync_run_id: int
    row_number: int | None = None
    sku: str | None = None
    code: str
    message: str
    severity: str
    raw_data: dict[str, Any] | None = None
    created_at: datetime


class SyncRunDetailOut(ApiModel):
    run: SyncRunSummary
    issues: list[SyncIssueOut]
    total_issues: int


class SyncRunListOut(ApiModel):
    items: list[SyncRunSummary]
    total: int
    limit: int
    offset: int


class ProductOut(ApiModel):
    sku: str
    name: str
    price_cents: int
    currency: str
    stock_quantity: int
    source_updated_at: datetime
    updated_at: datetime


class ProductListOut(ApiModel):
    items: list[ProductOut]
    total: int
    limit: int
    offset: int


class SourceRecordOut(ApiModel):
    source_code: str
    sku: str
    name: str
    price_cents: int
    currency: str
    stock_quantity: int
    source_updated_at: datetime
    ingested_at: datetime
    sync_run_id: int


class StockEventOut(ApiModel):
    event_id: str
    sku: str
    delta: int
    occurred_at: datetime
    ingested_at: datetime
    sync_run_id: int


class DiscrepancyOut(ApiModel):
    id: int
    sku: str
    kind: str
    status: str
    details: dict[str, Any]
    first_detected_at: datetime
    last_detected_at: datetime
    resolved_at: datetime | None = None


class DiscrepancyListOut(ApiModel):
    items: list[DiscrepancyOut]
    total: int
    limit: int
    offset: int


class ProductHistoryOut(ApiModel):
    product: ProductOut
    source_records: list[SourceRecordOut]
    stock_events: list[StockEventOut]
    discrepancies: list[DiscrepancyOut]


class KindCount(ApiModel):
    kind: str
    count: int


class SummaryOut(ApiModel):
    products: int
    sources: int
    stock_events: int
    sync_runs: int
    open_discrepancies: int
    resolved_discrepancies: int
    open_by_kind: list[KindCount] = Field(default_factory=list)
    latest_sync_run: SyncRunSummary | None = None


class StockLedgerRow(ApiModel):
    sku: str
    name: str
    erp_stock: int
    ledger_stock: int | None = None
    difference: int | None = None
    movement_count: int
    last_movement_at: datetime | None = None
    last_delta: int | None = None
    last_event_id: str | None = None


class StockLedgerReportOut(ApiModel):
    items: list[StockLedgerRow]
    limit: int
    offset: int


class RootOut(ApiModel):
    name: str
    version: str
    docs: str
    health: str


class DemoResetOut(ApiModel):
    runs: list[SyncRunSummary]
    summary: SummaryOut
