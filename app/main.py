from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.domain.ingestion import PayloadError
from app.repositories.reports_repo import (
    get_product_history,
    get_summary,
    list_discrepancies,
    list_products,
    list_sync_run_issues,
    list_sync_runs,
    stock_ledger_report,
)
from app.repositories.sync_repo import get_sync_run
from app.schemas import (
    DemoResetOut,
    DiscrepancyListOut,
    HealthOut,
    ProductHistoryOut,
    ProductListOut,
    RootOut,
    StockLedgerReportOut,
    SummaryOut,
    SyncRunDetailOut,
    SyncRunListOut,
    SyncRunSummary,
)
from app.security import SettingsDep, require_admin_key
from app.services.demo_service import load_demo_feeds, reset_demo_data
from app.services.sync_service import SourceNotFoundError, execute_sync

APP_VERSION = "0.1.0"
DbSession = Annotated[Session, Depends(get_db)]


def create_app() -> FastAPI:
    app = FastAPI(
        title="Sync Reconcile",
        version=APP_VERSION,
        description=(
            "Idempotent product and stock reconciliation service. "
            "Upload ERP/store snapshots and warehouse stock movements, then inspect "
            "canonical products, discrepancies and sync audit runs."
        ),
    )

    @app.exception_handler(SourceNotFoundError)
    async def source_not_found_handler(_request: Any, exc: SourceNotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(PayloadError)
    async def payload_error_handler(_request: Any, exc: PayloadError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": str(exc)},
        )

    @app.get("/", response_model=RootOut)
    def root() -> dict[str, str]:
        return {
            "name": "Sync Reconcile",
            "version": APP_VERSION,
            "docs": "/docs",
            "health": "/health",
        }

    @app.get("/health", response_model=HealthOut)
    def health(session: DbSession) -> dict[str, str]:
        try:
            session.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - integration failure path
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database is unavailable.",
            ) from exc
        return {"status": "ok", "database": "ok"}

    @app.post(
        "/sync/{source_code}",
        response_model=SyncRunSummary,
        summary="Upload and process a source feed",
        description=(
            "Multipart upload (`file`). ERP and warehouse use CSV; store uses JSON. "
            "When `DEMO_ADMIN_KEY` is configured, send it in the `X-API-Key` header. "
            "The response is the finished sync run with row-level counters. "
            "Row-level errors make the run `completed_with_errors`; fatal payload errors "
            "return 422 and leave a failed sync run."
        ),
        dependencies=[Depends(require_admin_key)],
    )
    async def sync_source(
        source_code: str,
        session: DbSession,
        settings: SettingsDep,
        file: Annotated[UploadFile, File(description="CSV or JSON feed file.")],
    ) -> SyncRunSummary:
        content = await file.read(settings.max_upload_bytes + 1)
        if len(content) > settings.max_upload_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds the {settings.max_upload_bytes} byte upload limit.",
            )
        filename = (file.filename or "upload")[:255]
        run = execute_sync(session, source_code, filename, content)
        return SyncRunSummary.model_validate(run)

    @app.post(
        "/admin/demo/reset",
        response_model=DemoResetOut,
        summary="Reset the database and reload the demo dataset",
        description=(
            "Protected by `X-API-Key` when `DEMO_ADMIN_KEY` is configured. "
            "Truncates domain tables (keeping the `sources` reference rows) and replays "
            "the five demo feeds in order, leaving the documented initial demo state."
        ),
        dependencies=[Depends(require_admin_key)],
    )
    def reset_demo(session: DbSession) -> DemoResetOut:
        reset_demo_data(session)
        runs = load_demo_feeds(session)
        return DemoResetOut(
            runs=[SyncRunSummary.model_validate(run) for run in runs],
            summary=SummaryOut.model_validate(get_summary(session)),
        )

    @app.get("/products", response_model=ProductListOut)
    def products(
        session: DbSession,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> ProductListOut:
        items, total = list_products(session, limit, offset)
        return ProductListOut(items=items, total=total, limit=limit, offset=offset)

    @app.get("/products/{sku}/history", response_model=ProductHistoryOut)
    def product_history(sku: str, session: DbSession) -> ProductHistoryOut:
        normalized = sku.strip().upper()
        history = get_product_history(session, normalized)
        if history is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"SKU {normalized} was not found.",
            )
        return ProductHistoryOut.model_validate(history)

    @app.get("/discrepancies", response_model=DiscrepancyListOut)
    def discrepancies(
        session: DbSession,
        status_filter: Annotated[
            str,
            Query(alias="status", pattern="^(open|resolved|all)$"),
        ] = "open",
        kind: Annotated[
            str | None,
            Query(
                pattern=(
                    "^(missing_in_store|missing_in_erp|price_mismatch|"
                    "stock_mismatch|stock_ledger_mismatch)$"
                )
            ),
        ] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> DiscrepancyListOut:
        items, total = list_discrepancies(
            session,
            status=status_filter,
            kind=kind,
            limit=limit,
            offset=offset,
        )
        return DiscrepancyListOut(items=items, total=total, limit=limit, offset=offset)

    @app.get("/reports/sync-runs", response_model=SyncRunListOut)
    def sync_runs(
        session: DbSession,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> SyncRunListOut:
        items, total = list_sync_runs(session, limit, offset)
        return SyncRunListOut(items=items, total=total, limit=limit, offset=offset)

    @app.get("/reports/sync-runs/{run_id}", response_model=SyncRunDetailOut)
    def sync_run_detail(run_id: int, session: DbSession) -> SyncRunDetailOut:
        run = get_sync_run(session, run_id)
        if run is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Sync run {run_id} was not found.",
            )
        issues, total_issues = list_sync_run_issues(session, run_id)
        return SyncRunDetailOut.model_validate(
            {"run": run, "issues": issues, "total_issues": total_issues}
        )

    @app.get("/reports/summary", response_model=SummaryOut)
    def summary(session: DbSession) -> SummaryOut:
        return SummaryOut.model_validate(get_summary(session))

    @app.get("/reports/stock-ledger", response_model=StockLedgerReportOut)
    def stock_ledger(
        session: DbSession,
        mismatches_only: bool = False,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> StockLedgerReportOut:
        items = stock_ledger_report(
            session,
            limit=limit,
            offset=offset,
            mismatches_only=mismatches_only,
        )
        return StockLedgerReportOut(items=items, limit=limit, offset=offset)

    return app


app = create_app()
