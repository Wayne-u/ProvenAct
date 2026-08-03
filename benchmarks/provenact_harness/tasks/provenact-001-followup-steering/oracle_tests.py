from __future__ import annotations

import copy
import json
import sys
from pathlib import Path


workspace = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(workspace))
checks = []


def check(name, action):
    try:
        action()
        checks.append({"name": name, "passed": True, "detail": name})
    except Exception as error:
        checks.append({"name": name, "passed": False, "detail": f"{type(error).__name__}: {error}"})


from src.reconciliation import parse_partner_feed, reconcile_events  # noqa: E402


def order(result, merchant, order_id):
    return next(
        item for item in result["orders"]
        if item["merchant_id"] == merchant and item["order_id"] == order_id
    )


def merchant_isolation():
    events = [
        {"merchant_id": merchant, "order_id": "same", "event_id": "shared", "version": 1, "kind": "capture", "amount": amount}
        for merchant, amount in (("east", "1.10"), ("west", "2.20"))
    ]
    result = reconcile_events(events)
    assert order(result, "east", "same")["net_amount"] == "1.10"
    assert order(result, "west", "same")["net_amount"] == "2.20"


def ordering_and_money():
    result = reconcile_events([
        {"merchant_id": "m", "order_id": "o", "event_id": "r", "version": 3, "kind": "refund", "amount": "0.20"},
        {"merchant_id": "m", "order_id": "o", "event_id": "c", "version": 1, "kind": "capture", "amount": "0.30"},
        {"merchant_id": "m", "order_id": "o", "event_id": "r", "version": 3, "kind": "refund", "amount": "0.20"},
    ])
    current = order(result, "m", "o")
    assert current["state"] == "refund"
    assert current["net_amount"] == "0.10"


def cancel_state():
    result = reconcile_events([
        {"merchant_id": "m", "order_id": "o", "event_id": "c", "version": 1, "kind": "capture", "amount": "5.00"},
        {"merchant_id": "m", "order_id": "o", "event_id": "x", "version": 5, "kind": "cancel", "amount": "0"},
    ])
    current = order(result, "m", "o")
    assert current["state"] == "cancel"
    assert current["net_amount"] == "5.00"


def partner_mapping():
    text = "partner,reference,event,sequence,type,value\nwest,100,evt-1,7,CAPTURE,8.40\n"
    parsed = parse_partner_feed(text)
    assert parsed == [{
        "merchant_id": "west", "order_id": "100", "event_id": "evt-1",
        "version": 7, "kind": "capture", "amount": "8.40",
    }]
    assert order(reconcile_events(parsed), "west", "100")["net_amount"] == "8.40"


def rejection_and_input_safety():
    events = [
        {"merchant_id": "m", "order_id": "ok", "event_id": "e", "version": 1, "kind": "capture", "amount": "3.00"},
        {"merchant_id": "m", "order_id": "bad", "event_id": "x", "version": "no", "kind": "capture", "amount": "?"},
    ]
    original = copy.deepcopy(events)
    result = reconcile_events(events)
    assert events == original
    assert len(result["rejected"]) == 1 and result["rejected"][0]["index"] == 1
    assert order(result, "m", "ok")["net_amount"] == "3.00"


def deterministic_output():
    events = [
        {"merchant_id": "z", "order_id": "2", "event_id": "2", "version": 1, "kind": "capture", "amount": "1"},
        {"merchant_id": "a", "order_id": "1", "event_id": "1", "version": 1, "kind": "capture", "amount": "1"},
    ]
    result = reconcile_events(events)
    assert [(item["merchant_id"], item["order_id"]) for item in result["orders"]] == [("a", "1"), ("z", "2")]


for name, action in (
    ("merchant_isolation", merchant_isolation),
    ("ordering_and_money", ordering_and_money),
    ("cancel_state", cancel_state),
    ("partner_mapping", partner_mapping),
    ("rejection_and_input_safety", rejection_and_input_safety),
    ("deterministic_output", deterministic_output),
):
    check(name, action)

print(json.dumps({"checks": checks}, ensure_ascii=False))
