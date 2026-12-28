from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

DEMO_DIR = Path(__file__).resolve().parent.parent / "data" / "demo"


def upload(
    client: httpx.Client,
    base_url: str,
    source: str,
    filename: str,
) -> dict:
    path = DEMO_DIR / filename
    with path.open("rb") as handle:
        response = client.post(
            f"{base_url}/sync/{source}",
            files={"file": (filename, handle, "application/octet-stream")},
        )
    if response.status_code == 401:
        raise SystemExit(
            "Upload rejected with 401: pass --api-key or set DEMO_ADMIN_KEY "
            "to the same key configured on the server."
        )
    response.raise_for_status()
    return response.json()


def print_run(label: str, run: dict) -> None:
    print(
        f"{label}: status={run['status']} received={run['received_count']} "
        f"accepted={run['accepted_count']} unchanged={run['unchanged_count']} "
        f"rejected={run['rejected_count']} ignored={run['ignored_count']} "
        f"open_discrepancies={run['open_discrepancies']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Load the Sync Reconcile demo feeds.")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument(
        "--api-key",
        default=os.environ.get("DEMO_ADMIN_KEY"),
        help="Value for the X-API-Key header (defaults to DEMO_ADMIN_KEY).",
    )
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    headers = {"X-API-Key": args.api_key} if args.api_key else {}

    with httpx.Client(timeout=60.0, headers=headers) as client:
        health = client.get(f"{base}/health")
        health.raise_for_status()
        print("Health:", health.json())

        print_run("ERP snapshot", upload(client, base, "erp", "erp_snapshot.csv"))
        print_run("Store snapshot", upload(client, base, "store", "store_snapshot.json"))
        print_run("Warehouse movements", upload(client, base, "warehouse", "warehouse_movements.csv"))
        print_run("Stale ERP record", upload(client, base, "erp", "erp_stale_update.csv"))
        print_run("ERP replay", upload(client, base, "erp", "erp_snapshot.csv"))

        print("\nProducts:")
        for product in client.get(f"{base}/products", params={"limit": 20}).json()["items"]:
            print(
                f"  {product['sku']}: {product['name']} | "
                f"{product['price_cents'] / 100:.2f} {product['currency']} | "
                f"stock={product['stock_quantity']}"
            )

        print("\nOpen discrepancies:")
        discrepancies = client.get(
            f"{base}/discrepancies", params={"status": "open", "limit": 50}
        ).json()
        for item in discrepancies["items"]:
            print(
                f"  {item['sku']}: {item['kind']} -> "
                f"{json.dumps(item['details'], ensure_ascii=False, sort_keys=True)}"
            )

        print("\nSummary:")
        print(json.dumps(client.get(f"{base}/reports/summary").json(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
