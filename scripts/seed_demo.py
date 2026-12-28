"""Reset a Sync Reconcile deployment to the initial documented demo state.

Calls the protected ``POST /admin/demo/reset`` endpoint, which truncates the
domain tables and replays the five demo feeds through the real sync pipeline.
Works against local Docker or the public Vercel demo.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset and reload the Sync Reconcile demo.")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("SYNC_RECONCILE_URL", "http://localhost:8000"),
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("DEMO_ADMIN_KEY"),
        help="Value for the X-API-Key header (defaults to DEMO_ADMIN_KEY).",
    )
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    headers = {"X-API-Key": args.api_key} if args.api_key else {}

    response = httpx.post(f"{base}/admin/demo/reset", headers=headers, timeout=120.0)
    if response.status_code == 401:
        raise SystemExit(
            "Reset rejected with 401: pass --api-key or set DEMO_ADMIN_KEY "
            "to the same key configured on the server."
        )
    response.raise_for_status()
    payload = response.json()

    for run in payload["runs"]:
        print(
            f"{run['source_code']:9} {run['filename']}: status={run['status']} "
            f"received={run['received_count']} accepted={run['accepted_count']} "
            f"unchanged={run['unchanged_count']} rejected={run['rejected_count']} "
            f"ignored={run['ignored_count']}"
        )
    summary = payload["summary"]
    print(
        "\nDemo ready: "
        f"{summary['products']} products, {summary['stock_events']} stock events, "
        f"{summary['open_discrepancies']} open discrepancies, "
        f"{summary['resolved_discrepancies']} resolved, {summary['sync_runs']} sync runs"
    )
    print(json.dumps(summary["open_by_kind"], ensure_ascii=False))


if __name__ == "__main__":
    main()
