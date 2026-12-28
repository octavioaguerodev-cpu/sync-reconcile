"""Parse and validate uploaded feeds before any database write.

The functions here are pure: they receive raw bytes and return prepared records
plus auditable row-level issues. Database idempotency and stale-record checks
happen later in the sync service.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

SKU_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,49}$")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
INTEGER_PATTERN = re.compile(r"^-?\d+$")
EVENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")

PRODUCT_REQUIRED_COLUMNS = {"sku", "name", "price", "currency", "stock", "updated_at"}
STOCK_REQUIRED_COLUMNS = {"event_id", "sku", "delta", "occurred_at"}


class PayloadError(ValueError):
    """Fatal batch-level parse error (unsupported shape, bad headers, invalid JSON)."""


class RowValidationError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SourceSpec:
    code: str
    name: str
    feed_kind: str
    file_format: str
    is_authoritative: bool


@dataclass(frozen=True)
class RawRow:
    row_number: int
    data: dict[str, Any]


@dataclass(frozen=True)
class ProductSnapshot:
    sku: str
    name: str
    price_cents: int
    currency: str
    stock_quantity: int
    source_updated_at: datetime


@dataclass(frozen=True)
class StockMovement:
    event_id: str
    sku: str
    delta: int
    occurred_at: datetime


@dataclass(frozen=True)
class RowIssue:
    row_number: int | None
    sku: str | None
    code: str
    message: str
    severity: str
    raw_data: dict[str, Any] | None


@dataclass(frozen=True)
class PreparedProduct:
    row_number: int
    snapshot: ProductSnapshot


@dataclass(frozen=True)
class PreparedStockEvent:
    row_number: int
    movement: StockMovement


@dataclass(frozen=True)
class ProductBatch:
    records: list[PreparedProduct]
    issues: list[RowIssue]
    received: int
    rejected_rows: int
    ignored_rows: int


@dataclass(frozen=True)
class StockBatch:
    events: list[PreparedStockEvent]
    issues: list[RowIssue]
    received: int
    rejected_rows: int
    ignored_rows: int


def decode_payload(source: SourceSpec, payload: bytes) -> list[RawRow]:
    """Decode the source format into normalized-key rows with row numbers."""
    if not payload or not payload.strip():
        raise PayloadError("The uploaded file is empty.")

    if source.file_format == "csv":
        return _decode_csv(source, payload)
    if source.file_format == "json":
        return _decode_json(source, payload)
    raise PayloadError(f"Unsupported file format: {source.file_format}")


def _decode_csv(source: SourceSpec, payload: bytes) -> list[RawRow]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PayloadError("CSV must be UTF-8 encoded.") from exc

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise PayloadError("CSV must include a header row.")

    headers = [header.strip().lower() for header in reader.fieldnames]
    reader.fieldnames = headers
    required = STOCK_REQUIRED_COLUMNS if source.feed_kind == "stock_ledger" else PRODUCT_REQUIRED_COLUMNS
    missing = sorted(required - set(headers))
    if missing:
        raise PayloadError(f"CSV is missing required columns: {', '.join(missing)}")

    rows: list[RawRow] = []
    for row in reader:
        if not any((value or "").strip() for value in row.values() if isinstance(value, str)):
            continue
        normalized = {key: value for key, value in row.items() if key is not None}
        rows.append(RawRow(row_number=reader.line_num, data=normalized))
    return rows


def _decode_json(source: SourceSpec, payload: bytes) -> list[RawRow]:
    if source.feed_kind != "product_snapshot":
        raise PayloadError("JSON decoding is only supported for product snapshots.")
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PayloadError("JSON must be UTF-8 encoded.") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PayloadError(f"Invalid JSON: {exc.msg} at line {exc.lineno}.") from exc

    if isinstance(parsed, dict):
        items = parsed.get("products")
        if not isinstance(items, list):
            raise PayloadError("JSON object must contain a 'products' list.")
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise PayloadError("JSON payload must be a list or an object with a 'products' list.")

    rows: list[RawRow] = []
    for index, item in enumerate(items, start=1):
        if isinstance(item, dict):
            data = {str(key).strip().lower(): value for key, value in item.items()}
        else:
            data = {"value": item}
        rows.append(RawRow(row_number=index, data=data))
    return rows


def validate_product_batch(raw_rows: list[RawRow]) -> ProductBatch:
    """Validate rows, deduplicate exact repeats and reject conflicting duplicates."""
    issues: list[RowIssue] = []
    valid: list[PreparedProduct] = []
    raw_by_row = {row.row_number: row.data for row in raw_rows}
    rejected_rows = 0
    ignored_rows = 0

    for row in raw_rows:
        try:
            snapshot = _validate_product_row(row.data)
        except RowValidationError as exc:
            rejected_rows += 1
            issues.append(
                RowIssue(
                    row_number=row.row_number,
                    sku=_safe_sku(row.data.get("sku")),
                    code=exc.code,
                    message=exc.message,
                    severity="error",
                    raw_data=row.data,
                )
            )
        else:
            valid.append(PreparedProduct(row_number=row.row_number, snapshot=snapshot))

    grouped: dict[str, list[PreparedProduct]] = {}
    for prepared in valid:
        grouped.setdefault(prepared.snapshot.sku, []).append(prepared)

    records: list[PreparedProduct] = []
    for sku in sorted(grouped):
        group = grouped[sku]
        unique_values = list(dict.fromkeys(item.snapshot for item in group))
        if len(unique_values) > 1:
            rejected_rows += len(group)
            for item in group:
                issues.append(
                    RowIssue(
                        row_number=item.row_number,
                        sku=sku,
                        code="duplicate_sku_conflict",
                        message=(
                            f"SKU {sku} appears with different values within this batch; "
                            "no value from the conflicting group was applied."
                        ),
                        severity="error",
                        raw_data=raw_by_row.get(item.row_number),
                    )
                )
            continue

        records.append(group[0])
        for duplicate in group[1:]:
            ignored_rows += 1
            issues.append(
                RowIssue(
                    row_number=duplicate.row_number,
                    sku=sku,
                    code="duplicate_row_in_batch",
                    message=f"Exact duplicate row for SKU {sku} was ignored.",
                    severity="warning",
                    raw_data=raw_by_row.get(duplicate.row_number),
                )
            )

    return ProductBatch(
        records=records,
        issues=issues,
        received=len(raw_rows),
        rejected_rows=rejected_rows,
        ignored_rows=ignored_rows,
    )


def validate_stock_batch(raw_rows: list[RawRow]) -> StockBatch:
    """Validate stock movements and resolve exact/conflicting event duplicates."""
    issues: list[RowIssue] = []
    valid: list[PreparedStockEvent] = []
    raw_by_row = {row.row_number: row.data for row in raw_rows}
    rejected_rows = 0
    ignored_rows = 0

    for row in raw_rows:
        try:
            movement = _validate_stock_row(row.data)
        except RowValidationError as exc:
            rejected_rows += 1
            issues.append(
                RowIssue(
                    row_number=row.row_number,
                    sku=_safe_sku(row.data.get("sku")),
                    code=exc.code,
                    message=exc.message,
                    severity="error",
                    raw_data=row.data,
                )
            )
        else:
            valid.append(PreparedStockEvent(row_number=row.row_number, movement=movement))

    grouped: dict[str, list[PreparedStockEvent]] = {}
    for prepared in valid:
        grouped.setdefault(prepared.movement.event_id, []).append(prepared)

    events: list[PreparedStockEvent] = []
    for event_id in sorted(grouped):
        group = grouped[event_id]
        unique_values = list(dict.fromkeys(item.movement for item in group))
        if len(unique_values) > 1:
            rejected_rows += len(group)
            for item in group:
                issues.append(
                    RowIssue(
                        row_number=item.row_number,
                        sku=item.movement.sku,
                        code="duplicate_event_id_conflict",
                        message=(
                            f"Event {event_id} appears with different values within this batch; "
                            "none of the conflicting rows was applied."
                        ),
                        severity="error",
                        raw_data=raw_by_row.get(item.row_number),
                    )
                )
            continue

        events.append(group[0])
        for duplicate in group[1:]:
            ignored_rows += 1
            issues.append(
                RowIssue(
                    row_number=duplicate.row_number,
                    sku=duplicate.movement.sku,
                    code="duplicate_event_in_batch",
                    message=f"Exact duplicate event {event_id} was ignored.",
                    severity="warning",
                    raw_data=raw_by_row.get(duplicate.row_number),
                )
            )

    return StockBatch(
        events=events,
        issues=issues,
        received=len(raw_rows),
        rejected_rows=rejected_rows,
        ignored_rows=ignored_rows,
    )


def _validate_product_row(raw: dict[str, Any]) -> ProductSnapshot:
    sku = _parse_sku(_required(raw, "sku"))
    name = _parse_name(_required(raw, "name"))
    price_cents = _parse_price(_required(raw, "price"))
    currency = _parse_currency(_required(raw, "currency"))
    stock_quantity = _parse_stock(_required(raw, "stock"))
    source_updated_at = _parse_timestamp(_required(raw, "updated_at"), "updated_at")
    return ProductSnapshot(
        sku=sku,
        name=name,
        price_cents=price_cents,
        currency=currency,
        stock_quantity=stock_quantity,
        source_updated_at=source_updated_at,
    )


def _validate_stock_row(raw: dict[str, Any]) -> StockMovement:
    event_id = _parse_event_id(_required(raw, "event_id"))
    sku = _parse_sku(_required(raw, "sku"))
    delta = _parse_delta(_required(raw, "delta"))
    occurred_at = _parse_timestamp(_required(raw, "occurred_at"), "occurred_at")
    return StockMovement(event_id=event_id, sku=sku, delta=delta, occurred_at=occurred_at)


def _required(raw: dict[str, Any], field: str) -> Any:
    if field not in raw or raw[field] is None:
        raise RowValidationError("missing_field", f"{field} is required.")
    value = raw[field]
    if isinstance(value, str) and not value.strip():
        raise RowValidationError("missing_field", f"{field} is required.")
    return value


def _parse_sku(value: Any) -> str:
    if not isinstance(value, (str, int)):
        raise RowValidationError("invalid_sku", "sku must be a string.")
    sku = str(value).strip().upper()
    if not SKU_PATTERN.fullmatch(sku):
        raise RowValidationError(
            "invalid_sku",
            "sku must be 1-50 characters using letters, digits, dots, underscores or hyphens.",
        )
    return sku


def _safe_sku(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    return text[:50] or None


def _parse_name(value: Any) -> str:
    if not isinstance(value, str):
        raise RowValidationError("invalid_name", "name must be a string.")
    name = " ".join(value.split())
    if not name or len(name) > 200:
        raise RowValidationError("invalid_name", "name must contain 1-200 characters.")
    return name


def _parse_price(value: Any) -> int:
    text = str(value).strip()
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise RowValidationError("invalid_price", "price must be a decimal number.") from exc
    if not amount.is_finite() or amount < 0:
        raise RowValidationError("invalid_price", "price must be a finite non-negative number.")
    cents = amount * 100
    if cents != cents.to_integral_value():
        raise RowValidationError("invalid_price", "price must have at most two decimal places.")
    cents_int = int(cents)
    if cents_int > 10**12:
        raise RowValidationError("invalid_price", "price exceeds the supported limit.")
    return cents_int


def _parse_currency(value: Any) -> str:
    if not isinstance(value, str):
        raise RowValidationError("invalid_currency", "currency must be a three-letter code.")
    currency = value.strip().upper()
    if not CURRENCY_PATTERN.fullmatch(currency):
        raise RowValidationError("invalid_currency", "currency must be a three-letter ISO code.")
    return currency


def _parse_stock(value: Any) -> int:
    if isinstance(value, bool):
        raise RowValidationError("invalid_stock", "stock must be an integer.")
    if isinstance(value, int):
        stock = value
    elif isinstance(value, str) and INTEGER_PATTERN.fullmatch(value.strip()):
        stock = int(value.strip())
    else:
        raise RowValidationError("invalid_stock", "stock must be an integer.")
    if stock < 0:
        raise RowValidationError("invalid_stock", "stock must be non-negative.")
    if stock > 10**9:
        raise RowValidationError("invalid_stock", "stock exceeds the supported limit.")
    return stock


def _parse_delta(value: Any) -> int:
    if isinstance(value, bool):
        raise RowValidationError("invalid_delta", "delta must be a non-zero integer.")
    if isinstance(value, int):
        delta = value
    elif isinstance(value, str) and INTEGER_PATTERN.fullmatch(value.strip()):
        delta = int(value.strip())
    else:
        raise RowValidationError("invalid_delta", "delta must be a non-zero integer.")
    if delta == 0:
        raise RowValidationError("invalid_delta", "delta must be non-zero.")
    if abs(delta) > 10**9:
        raise RowValidationError("invalid_delta", "delta exceeds the supported limit.")
    return delta


def _parse_event_id(value: Any) -> str:
    if not isinstance(value, (str, int)):
        raise RowValidationError("invalid_event_id", "event_id must be a string.")
    event_id = str(value).strip()
    if not EVENT_ID_PATTERN.fullmatch(event_id):
        raise RowValidationError(
            "invalid_event_id",
            "event_id must be 1-80 characters using letters, digits, dots, colons or hyphens.",
        )
    return event_id


def _parse_timestamp(value: Any, field: str) -> datetime:
    if not isinstance(value, str):
        raise RowValidationError("invalid_timestamp", f"{field} must be an ISO-8601 string.")
    text = value.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise RowValidationError("invalid_timestamp", f"{field} must be an ISO-8601 timestamp.") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
