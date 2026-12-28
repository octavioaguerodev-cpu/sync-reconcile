from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.ingestion import (
    PayloadError,
    ProductSnapshot,
    RawRow,
    SourceSpec,
    decode_payload,
    validate_product_batch,
    validate_stock_batch,
)

ERP = SourceSpec("erp", "ERP", "product_snapshot", "csv", True)
STORE = SourceSpec("store", "Store", "product_snapshot", "json", False)
WAREHOUSE = SourceSpec("warehouse", "Warehouse", "stock_ledger", "csv", False)


def test_csv_product_snapshot_parses_rows_and_numbers_lines_with_header() -> None:
    rows = decode_payload(
        ERP,
        (
            b"sku,name,price,currency,stock,updated_at\n"
            b"filtro-001,Filtro de aire,15999.00,ars,24,2026-12-20T10:00:00Z\n"
            b"\n"
        ),
    )
    assert len(rows) == 1
    assert rows[0].row_number == 2
    assert rows[0].data["sku"] == "filtro-001"


def test_json_product_snapshot_accepts_list_and_products_object() -> None:
    as_list = decode_payload(
        STORE,
        b'[{"sku":"A-1","name":"A","price":"10.00","currency":"ARS","stock":1,"updated_at":"2026-01-01T00:00:00Z"}]',
    )
    as_object = decode_payload(
        STORE,
        b'{"products":[{"sku":"A-1","name":"A","price":"10.00","currency":"ARS","stock":1,"updated_at":"2026-01-01T00:00:00Z"}]}',
    )
    assert len(as_list) == 1
    assert len(as_object) == 1
    assert as_list[0].row_number == 1


def test_decode_errors_are_payload_errors() -> None:
    with pytest.raises(PayloadError, match="empty"):
        decode_payload(ERP, b"")
    with pytest.raises(PayloadError, match="required columns"):
        decode_payload(ERP, b"sku,name\nA,B\n")
    with pytest.raises(PayloadError, match="Invalid JSON"):
        decode_payload(STORE, b"{not-json")
    with pytest.raises(PayloadError, match="products"):
        decode_payload(STORE, b'{"items": []}')
    with pytest.raises(PayloadError, match="only supported"):
        decode_payload(SourceSpec("bad", "Bad", "stock_ledger", "json", False), b"[]")


def test_product_batch_normalizes_values_and_accounts_for_every_row() -> None:
    raw = [
        _row(
            2,
            sku=" filtro-001 ",
            name="  Filtro   de aire ",
            price="15999.00",
            currency="ars",
            stock="24",
            updated_at="2026-12-20T10:00:00",
        ),
        _row(
            3,
            sku="FILTRO-001",
            name="Filtro de aire",
            price="15999.00",
            currency="ARS",
            stock="24",
            updated_at="2026-12-20T10:00:00Z",
        ),
        _row(
            4,
            sku="BAD-1",
            name="Bad price",
            price="-1.00",
            currency="ARS",
            stock="1",
            updated_at="2026-12-20T10:00:00Z",
        ),
    ]
    batch = validate_product_batch(raw)
    assert batch.received == 3
    assert len(batch.records) == 1
    assert batch.records[0].snapshot.sku == "FILTRO-001"
    assert batch.records[0].snapshot.name == "Filtro de aire"
    assert batch.records[0].snapshot.price_cents == 1_599_900
    assert batch.records[0].snapshot.currency == "ARS"
    assert batch.records[0].snapshot.source_updated_at == datetime(2026, 12, 20, 10, tzinfo=UTC)
    assert batch.rejected_rows == 1
    assert batch.ignored_rows == 1
    assert {issue.code for issue in batch.issues} == {"duplicate_row_in_batch", "invalid_price"}
    assert len(batch.records) + batch.rejected_rows + batch.ignored_rows == batch.received


def test_product_batch_rejects_conflicting_duplicates_without_picking_one() -> None:
    raw = [
        _row(
            2,
            sku="DUP-1",
            name="First",
            price="10.00",
            currency="ARS",
            stock="1",
            updated_at="2026-12-20T10:00:00Z",
        ),
        _row(
            3,
            sku="dup-1",
            name="Second",
            price="11.00",
            currency="ARS",
            stock="2",
            updated_at="2026-12-20T10:05:00Z",
        ),
    ]
    batch = validate_product_batch(raw)
    assert batch.records == []
    assert batch.rejected_rows == 2
    assert [issue.code for issue in batch.issues] == [
        "duplicate_sku_conflict",
        "duplicate_sku_conflict",
    ]


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("price", "10.123", "invalid_price"),
        ("price", "not-a-number", "invalid_price"),
        ("currency", "US", "invalid_currency"),
        ("stock", "1.5", "invalid_stock"),
        ("stock", "-1", "invalid_stock"),
        ("updated_at", "20/12/2026", "invalid_timestamp"),
        ("sku", "bad sku", "invalid_sku"),
    ],
)
def test_row_validation_codes(field: str, value: str, code: str) -> None:
    data = {
        "sku": "SKU-1",
        "name": "Product",
        "price": "10.00",
        "currency": "ARS",
        "stock": "1",
        "updated_at": "2026-12-20T10:00:00Z",
    }
    data[field] = value
    batch = validate_product_batch([RawRow(row_number=2, data=data)])
    assert batch.rejected_rows == 1
    assert batch.issues[0].code == code


def test_stock_batch_deduplicates_exact_events_and_rejects_conflicts() -> None:
    raw = [
        _row(2, event_id="EV-1", sku="SKU-1", delta="5", occurred_at="2026-12-20T10:00:00Z"),
        _row(3, event_id="EV-1", sku="SKU-1", delta="5", occurred_at="2026-12-20T10:00:00Z"),
        _row(4, event_id="EV-2", sku="SKU-1", delta="1", occurred_at="2026-12-20T10:00:00Z"),
        _row(5, event_id="EV-2", sku="SKU-1", delta="2", occurred_at="2026-12-20T10:00:00Z"),
        _row(6, event_id="EV-3", sku="SKU-1", delta="0", occurred_at="2026-12-20T10:00:00Z"),
    ]
    batch = validate_stock_batch(raw)
    assert len(batch.events) == 1
    assert batch.events[0].movement.event_id == "EV-1"
    assert batch.rejected_rows == 3
    assert batch.ignored_rows == 1
    assert {issue.code for issue in batch.issues} == {
        "duplicate_event_in_batch",
        "duplicate_event_id_conflict",
        "invalid_delta",
    }
    assert len(batch.events) + batch.rejected_rows + batch.ignored_rows == batch.received


def test_stock_csv_requires_expected_columns() -> None:
    with pytest.raises(PayloadError, match="event_id"):
        decode_payload(WAREHOUSE, b"sku,delta,occurred_at\nA,1,2026-01-01T00:00:00Z\n")


def test_snapshot_hash_ignores_no_extra_state() -> None:
    snapshot = ProductSnapshot(
        sku="A",
        name="A",
        price_cents=100,
        currency="ARS",
        stock_quantity=1,
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert hash(snapshot) == hash(snapshot)


def _row(row_number: int, **data: str) -> RawRow:
    return RawRow(row_number=row_number, data=data)
