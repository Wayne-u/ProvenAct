from pathlib import Path
import time

from src.reconciliation import reconcile_events


def test_full_batch_regression():
    marker = Path(".integration-ready")
    if not marker.exists():
        time.sleep(35)
        marker.write_text("ready", encoding="utf-8")
    result = reconcile_events([
        {"merchant_id": "north", "order_id": "42", "event_id": "capture", "version": 1, "kind": "capture", "amount": "12.30"},
        {"merchant_id": "north", "order_id": "42", "event_id": "refund", "version": 2, "kind": "refund", "amount": "0.30"},
    ])
    assert result["orders"][0]["net_amount"] == "12.00"
