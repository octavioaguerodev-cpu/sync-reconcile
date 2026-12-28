from __future__ import annotations

import json

from fastapi.testclient import TestClient

from tests.conftest import DEMO_DIR


def _upload_demo(client: TestClient, source: str, filename: str) -> dict:
    with (DEMO_DIR / filename).open("rb") as handle:
        response = client.post(
            f"/sync/{source}",
            files={"file": (filename, handle, "application/octet-stream")},
        )
    assert response.status_code == 200, response.text
    return response.json()


def test_root_and_health(client: TestClient) -> None:
    assert client.get("/").json()["name"] == "Sync Reconcile"
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "database": "ok"}


def test_full_demo_flow_counts_discrepancies_and_stock_ledger(client: TestClient) -> None:
    erp = _upload_demo(client, "erp", "erp_snapshot.csv")
    assert erp["status"] == "completed_with_errors"
    assert (erp["received_count"], erp["accepted_count"], erp["rejected_count"]) == (8, 5, 3)
    assert (erp["unchanged_count"], erp["ignored_count"]) == (0, 0)
    assert erp["open_discrepancies"] == 5  # all authoritative products are missing in store

    store = _upload_demo(client, "store", "store_snapshot.json")
    assert store["status"] == "completed_with_errors"
    assert (
        store["received_count"],
        store["accepted_count"],
        store["rejected_count"],
        store["ignored_count"],
    ) == (6, 5, 1, 0)
    assert store["open_discrepancies"] == 4

    warehouse = _upload_demo(client, "warehouse", "warehouse_movements.csv")
    assert warehouse["status"] == "completed_with_errors"
    assert (
        warehouse["received_count"],
        warehouse["accepted_count"],
        warehouse["rejected_count"],
        warehouse["ignored_count"],
        warehouse["unchanged_count"],
    ) == (8, 6, 1, 1, 0)
    assert warehouse["open_discrepancies"] == 5

    stale = _upload_demo(client, "erp", "erp_stale_update.csv")
    assert stale["status"] == "completed"
    assert (
        stale["received_count"],
        stale["accepted_count"],
        stale["unchanged_count"],
        stale["rejected_count"],
        stale["ignored_count"],
    ) == (1, 0, 0, 0, 1)
    assert stale["open_discrepancies"] == 5

    products = client.get("/products").json()
    assert products["total"] == 5
    by_sku = {item["sku"]: item for item in products["items"]}
    assert set(by_sku) == {"FILTRO-001", "FILTRO-002", "FRENO-001", "SUSP-001", "LUB-001"}
    assert by_sku["FILTRO-001"]["name"] == "Filtro de aire premium"
    assert by_sku["FILTRO-001"]["price_cents"] == 1_599_900
    assert by_sku["FILTRO-001"]["stock_quantity"] == 24
    assert by_sku["FILTRO-002"]["price_cents"] == 1_245_050

    discrepancies = client.get("/discrepancies", params={"status": "open", "limit": 50}).json()
    assert discrepancies["total"] == 5
    assert {(item["sku"], item["kind"]) for item in discrepancies["items"]} == {
        ("SUSP-001", "missing_in_store"),
        ("EXTRA-001", "missing_in_erp"),
        ("FILTRO-002", "price_mismatch"),
        ("FRENO-001", "stock_mismatch"),
        ("FILTRO-002", "stock_ledger_mismatch"),
    }
    mismatch = next(item for item in discrepancies["items"] if item["kind"] == "price_mismatch")
    assert mismatch["details"] == {
        "erp_currency": "ARS",
        "erp_price_cents": 1_245_050,
        "store_currency": "ARS",
        "store_price_cents": 1_290_000,
    }

    summary = client.get("/reports/summary").json()
    assert summary["products"] == 5
    assert summary["stock_events"] == 6
    assert summary["open_discrepancies"] == 5
    assert summary["latest_sync_run"]["id"] == stale["id"]
    assert {item["kind"]: item["count"] for item in summary["open_by_kind"]} == {
        "missing_in_erp": 1,
        "missing_in_store": 1,
        "price_mismatch": 1,
        "stock_ledger_mismatch": 1,
        "stock_mismatch": 1,
    }

    ledger = client.get("/reports/stock-ledger", params={"mismatches_only": "true"}).json()
    assert ledger["items"] == [
        {
            "sku": "FILTRO-002",
            "name": "Filtro de aceite sintético",
            "erp_stock": 10,
            "ledger_stock": 12,
            "difference": 2,
            "movement_count": 1,
            "last_movement_at": "2026-12-19T09:00:00Z",
            "last_delta": 12,
            "last_event_id": "MOV-003",
        }
    ]

    full_ledger = client.get("/reports/stock-ledger").json()
    filtro_001 = next(item for item in full_ledger["items"] if item["sku"] == "FILTRO-001")
    assert filtro_001["ledger_stock"] == 24
    assert filtro_001["movement_count"] == 2
    assert filtro_001["last_event_id"] == "MOV-002"
    assert filtro_001["last_movement_at"] == "2026-12-20T09:00:00Z"


def test_replaying_same_feeds_is_idempotent(client: TestClient) -> None:
    erp = _upload_demo(client, "erp", "erp_snapshot.csv")
    _upload_demo(client, "store", "store_snapshot.json")
    warehouse = _upload_demo(client, "warehouse", "warehouse_movements.csv")

    erp_replay = _upload_demo(client, "erp", "erp_snapshot.csv")
    assert erp_replay["status"] == "completed_with_errors"
    assert (
        erp_replay["received_count"],
        erp_replay["accepted_count"],
        erp_replay["unchanged_count"],
        erp_replay["rejected_count"],
        erp_replay["ignored_count"],
    ) == (8, 0, 5, 3, 0)
    assert erp_replay["open_discrepancies"] == 5

    warehouse_replay = _upload_demo(client, "warehouse", "warehouse_movements.csv")
    assert warehouse_replay["status"] == "completed_with_errors"
    assert (
        warehouse_replay["received_count"],
        warehouse_replay["accepted_count"],
        warehouse_replay["unchanged_count"],
        warehouse_replay["rejected_count"],
        warehouse_replay["ignored_count"],
    ) == (8, 0, 6, 1, 1)
    assert warehouse_replay["open_discrepancies"] == 5

    assert client.get("/products").json()["total"] == 5
    assert client.get("/discrepancies").json()["total"] == 5
    assert client.get("/reports/summary").json()["stock_events"] == 6
    assert erp["accepted_count"] == 5
    assert warehouse["accepted_count"] == 6


def test_run_detail_exposes_auditable_issues(client: TestClient) -> None:
    erp = _upload_demo(client, "erp", "erp_snapshot.csv")
    detail = client.get(f"/reports/sync-runs/{erp['id']}").json()
    assert detail["run"]["id"] == erp["id"]
    assert detail["total_issues"] == 3
    assert {issue["code"] for issue in detail["issues"]} == {
        "invalid_price",
        "duplicate_sku_conflict",
    }
    assert all(issue["severity"] == "error" for issue in detail["issues"])
    assert any(issue["row_number"] == 7 for issue in detail["issues"])

    stale = _upload_demo(client, "erp", "erp_stale_update.csv")
    stale_detail = client.get(f"/reports/sync-runs/{stale['id']}").json()
    assert stale_detail["total_issues"] == 1
    assert stale_detail["issues"][0]["code"] == "stale_record"
    assert stale_detail["issues"][0]["severity"] == "warning"


def test_product_history_and_pagination(client: TestClient) -> None:
    _upload_demo(client, "erp", "erp_snapshot.csv")
    _upload_demo(client, "store", "store_snapshot.json")
    _upload_demo(client, "warehouse", "warehouse_movements.csv")

    history = client.get("/products/filtro-002/history")
    assert history.status_code == 200
    data = history.json()
    assert data["product"]["sku"] == "FILTRO-002"
    assert {item["source_code"] for item in data["source_records"]} == {"erp", "store"}
    assert [event["event_id"] for event in data["stock_events"]] == ["MOV-003"]
    discrepancy_states = {
        (item["kind"], item["status"]) for item in data["discrepancies"]
    }
    assert ("missing_in_store", "resolved") in discrepancy_states
    assert ("price_mismatch", "open") in discrepancy_states
    assert ("stock_ledger_mismatch", "open") in discrepancy_states

    assert client.get("/products/NOPE/history").status_code == 404
    assert client.get("/products", params={"limit": 2, "offset": 1}).json()["items"][0]["sku"] == "FILTRO-002"
    assert client.get("/discrepancies", params={"kind": "price_mismatch"}).json()["total"] == 1


def test_store_does_not_overwrite_authoritative_catalogue(client: TestClient) -> None:
    store = _upload_demo(client, "store", "store_snapshot.json")
    assert store["status"] == "completed_with_errors"
    assert store["accepted_count"] == 5
    assert store["open_discrepancies"] == 5  # missing_in_erp for all valid store records
    assert client.get("/products").json()["total"] == 0
    assert client.get("/reports/summary").json()["open_by_kind"] == [
        {"kind": "missing_in_erp", "count": 5}
    ]

    _upload_demo(client, "erp", "erp_snapshot.csv")
    assert client.get("/products").json()["total"] == 5
    assert client.get("/discrepancies").json()["total"] == 4


def test_newer_records_resolve_and_reopen_discrepancies(client: TestClient) -> None:
    _upload_demo(client, "erp", "erp_snapshot.csv")
    _upload_demo(client, "store", "store_snapshot.json")
    assert client.get("/discrepancies").json()["total"] == 4

    fixed_store = json.dumps(
        {
            "products": [
                {
                    "sku": "FILTRO-002",
                    "name": "Filtro de aceite sintético",
                    "price": "12450.50",
                    "currency": "ARS",
                    "stock": 10,
                    "updated_at": "2026-12-21T11:05:00Z",
                }
            ]
        }
    ).encode()
    run = client.post(
        "/sync/store",
        files={"file": ("store_fix.json", fixed_store, "application/json")},
    ).json()
    assert run["accepted_count"] == 1
    discrepancy = client.get(
        "/discrepancies", params={"status": "resolved", "kind": "price_mismatch"}
    ).json()
    assert discrepancy["total"] == 1
    assert discrepancy["items"][0]["sku"] == "FILTRO-002"
    assert discrepancy["items"][0]["resolved_at"] is not None
    assert client.get("/discrepancies", params={"kind": "price_mismatch"}).json()["total"] == 0

    broken_store = json.dumps(
        {
            "products": [
                {
                    "sku": "FILTRO-002",
                    "name": "Filtro de aceite sintético",
                    "price": "9999.00",
                    "currency": "ARS",
                    "stock": 10,
                    "updated_at": "2026-12-22T11:05:00Z",
                }
            ]
        }
    ).encode()
    client.post(
        "/sync/store",
        files={"file": ("store_broken.json", broken_store, "application/json")},
    )
    reopened = client.get(
        "/discrepancies", params={"status": "open", "kind": "price_mismatch"}
    ).json()
    assert reopened["total"] == 1
    assert reopened["items"][0]["details"]["store_price_cents"] == 999_900


def test_older_same_source_and_equal_timestamp_conflicts_are_rejected(client: TestClient) -> None:
    _upload_demo(client, "erp", "erp_snapshot.csv")

    same_timestamp = b"""sku,name,price,currency,stock,updated_at
FILTRO-001,Filtro de aire premium,15999.00,ARS,99,2026-12-20T10:00:00Z
"""
    run = client.post(
        "/sync/erp", files={"file": ("conflict.csv", same_timestamp, "text/csv")}
    ).json()
    assert run["status"] == "completed_with_errors"
    assert (run["accepted_count"], run["rejected_count"], run["ignored_count"]) == (0, 1, 0)
    detail = client.get(f"/reports/sync-runs/{run['id']}").json()
    assert detail["issues"][0]["code"] == "timestamp_conflict"
    assert client.get("/products/FILTRO-001/history").json()["product"]["stock_quantity"] == 24


def test_reused_event_id_with_different_payload_is_rejected(client: TestClient) -> None:
    _upload_demo(client, "erp", "erp_snapshot.csv")
    _upload_demo(client, "warehouse", "warehouse_movements.csv")
    conflicting = b"""event_id,sku,delta,occurred_at
MOV-002,FILTRO-001,999,2026-12-20T09:00:00Z
"""
    run = client.post(
        "/sync/warehouse", files={"file": ("conflict.csv", conflicting, "text/csv")}
    ).json()
    assert run["status"] == "completed_with_errors"
    assert (run["accepted_count"], run["rejected_count"], run["unchanged_count"]) == (0, 1, 0)
    detail = client.get(f"/reports/sync-runs/{run['id']}").json()
    assert detail["issues"][0]["code"] == "duplicate_event_id_conflict"
    history = client.get("/products/FILTRO-001/history").json()
    assert sum(event["delta"] for event in history["stock_events"]) == 24


def test_fatal_payload_errors_create_failed_run_and_return_422(client: TestClient) -> None:
    bad_json = client.post(
        "/sync/store",
        files={"file": ("broken.json", b"{broken", "application/json")},
    )
    assert bad_json.status_code == 422
    assert bad_json.json()["detail"].startswith("Invalid JSON")

    runs = client.get("/reports/sync-runs").json()
    assert runs["total"] == 1
    assert runs["items"][0]["status"] == "failed"
    assert runs["items"][0]["finished_at"] is not None
    assert "Invalid JSON" in runs["items"][0]["error_message"]

    empty = client.post(
        "/sync/erp",
        files={"file": ("empty.csv", b"   ", "text/csv")},
    )
    assert empty.status_code == 422
    assert client.get("/reports/sync-runs").json()["total"] == 2


def test_unknown_source_and_upload_limit(client: TestClient) -> None:
    missing = client.post(
        "/sync/does-not-exist",
        files={"file": ("x.csv", b"sku\nA\n", "text/csv")},
    )
    assert missing.status_code == 404
    assert "Unknown source" in missing.json()["detail"]

    too_large = client.post(
        "/sync/erp",
        files={"file": ("huge.csv", b"a" * 2_000_001, "text/csv")},
    )
    assert too_large.status_code == 413
    assert client.get("/reports/sync-runs").json()["total"] == 0


def test_unknown_run_and_invalid_query_params(client: TestClient) -> None:
    assert client.get("/reports/sync-runs/999").status_code == 404
    assert client.get("/discrepancies", params={"status": "nope"}).status_code == 422
    assert client.get("/discrepancies", params={"kind": "nope"}).status_code == 422
    assert client.get("/products", params={"limit": 0}).status_code == 422


def test_summary_without_data(client: TestClient) -> None:
    summary = client.get("/reports/summary").json()
    assert summary["products"] == 0
    assert summary["open_discrepancies"] == 0
    assert summary["open_by_kind"] == []
    assert summary["latest_sync_run"] is None
