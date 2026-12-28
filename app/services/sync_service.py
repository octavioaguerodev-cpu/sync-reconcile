"""Orchestrate a sync run: parse, validate, apply, reconcile, finalize."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.domain.ingestion import (
    PayloadError,
    ProductBatch,
    SourceSpec,
    StockBatch,
    decode_payload,
    validate_product_batch,
    validate_stock_batch,
)
from app.repositories.reconcile_repo import reconcile_database
from app.repositories.sync_repo import (
    apply_product_snapshot,
    apply_stock_event,
    create_sync_run,
    finish_sync_run,
    get_source,
    get_sync_run,
    mark_run_failed,
    record_issue,
)


class SourceNotFoundError(LookupError):
    def __init__(self, source_code: str):
        super().__init__(f"Unknown source: {source_code}")
        self.source_code = source_code


def execute_sync(
    session: Session,
    source_code: str,
    filename: str | None,
    payload: bytes,
) -> dict[str, Any]:
    """Run an uploaded sync end to end and return the finished sync run."""
    source = get_source(session, source_code)
    if source is None:
        session.rollback()
        raise SourceNotFoundError(source_code)

    run_id = create_sync_run(session, source.code, filename)
    session.commit()

    try:
        raw_rows = decode_payload(source, payload)
        counts = _apply_batch(session, source, raw_rows, run_id)
        open_discrepancies = reconcile_database(session)
        status = "completed_with_errors" if counts["rejected"] > 0 else "completed"
        finish_sync_run(
            session,
            run_id,
            status=status,
            received=counts["received"],
            accepted=counts["accepted"],
            unchanged=counts["unchanged"],
            rejected=counts["rejected"],
            ignored=counts["ignored"],
            open_discrepancies=open_discrepancies,
        )
        session.commit()
    except PayloadError as exc:
        session.rollback()
        mark_run_failed(session, run_id, str(exc))
        session.commit()
        raise
    except Exception as exc:
        session.rollback()
        mark_run_failed(session, run_id, f"{type(exc).__name__}: {exc}")
        session.commit()
        raise

    finished = get_sync_run(session, run_id)
    if finished is None:  # pragma: no cover - defensive guard
        raise RuntimeError(f"Sync run {run_id} disappeared after commit")
    return finished


def _apply_batch(session: Session, source: SourceSpec, raw_rows: list[Any], run_id: int) -> dict[str, int]:
    # Serialize writers for the same source without blocking other sources.
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:source_code)::bigint)"),
        {"source_code": source.code},
    )

    if source.feed_kind == "stock_ledger":
        batch: StockBatch = validate_stock_batch(raw_rows)
        return _apply_stock_batch(session, batch, run_id)

    batch_products: ProductBatch = validate_product_batch(raw_rows)
    return _apply_product_batch(session, source, batch_products, run_id)


def _apply_product_batch(
    session: Session,
    source: SourceSpec,
    batch: ProductBatch,
    run_id: int,
) -> dict[str, int]:
    accepted = 0
    unchanged = 0
    rejected = batch.rejected_rows
    ignored = batch.ignored_rows

    for issue in batch.issues:
        record_issue(session, run_id, issue)

    for prepared in batch.records:
        outcome, issue = apply_product_snapshot(session, source, prepared, run_id)
        if outcome == "accepted":
            accepted += 1
        elif outcome == "unchanged":
            unchanged += 1
        elif outcome == "ignored":
            ignored += 1
            if issue is not None:
                record_issue(session, run_id, issue)
        else:
            rejected += 1
            if issue is not None:
                record_issue(session, run_id, issue)

    return {
        "received": batch.received,
        "accepted": accepted,
        "unchanged": unchanged,
        "rejected": rejected,
        "ignored": ignored,
    }


def _apply_stock_batch(session: Session, batch: StockBatch, run_id: int) -> dict[str, int]:
    accepted = 0
    unchanged = 0
    rejected = batch.rejected_rows
    ignored = batch.ignored_rows

    for issue in batch.issues:
        record_issue(session, run_id, issue)

    for prepared in batch.events:
        outcome, issue = apply_stock_event(session, prepared, run_id)
        if outcome == "accepted":
            accepted += 1
        elif outcome == "unchanged":
            unchanged += 1
        else:
            rejected += 1
            if issue is not None:
                record_issue(session, run_id, issue)

    return {
        "received": batch.received,
        "accepted": accepted,
        "unchanged": unchanged,
        "rejected": rejected,
        "ignored": ignored,
    }
