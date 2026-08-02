from src.reconciliation import reconcile_events


def test_latest_version_controls_state_without_losing_money_events():
    result = reconcile_events([
        {"merchant_id": "m1", "order_id": "o1", "event_id": "e2", "version": 2, "kind": "refund", "amount": "2.10"},
        {"merchant_id": "m1", "order_id": "o1", "event_id": "e1", "version": 1, "kind": "capture", "amount": "10.00"},
    ])
    assert result["orders"][0]["state"] == "refund"
    assert result["orders"][0]["net_amount"] == "7.90"


def test_duplicate_event_is_idempotent():
    event = {"merchant_id": "m1", "order_id": "o1", "event_id": "same", "version": 1, "kind": "capture", "amount": "4.25"}
    assert reconcile_events([event, dict(event)])["orders"][0]["net_amount"] == "4.25"


def test_bad_rows_are_rejected_without_mutating_input():
    source = [{"merchant_id": "m1"}]
    snapshot = [dict(item) for item in source]
    result = reconcile_events(source)
    assert len(result["rejected"]) == 1
    assert source == snapshot
