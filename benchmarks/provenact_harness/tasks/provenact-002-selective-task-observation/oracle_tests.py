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
        checks.append(
            {
                "name": name,
                "passed": False,
                "detail": f"{type(error).__name__}: {error}",
            }
        )


from src.settlement import reconcile_events  # noqa: E402


def payout(result, tenant, payout_id):
    return next(
        item
        for item in result["payouts"]
        if item["tenant_id"] == tenant and item["payout_id"] == payout_id
    )


def tenant_scoped_identity():
    rows = [
        {
            "tenant_id": tenant,
            "payout_id": "same",
            "event_id": "same",
            "version": 1,
            "kind": "credit",
            "amount": amount,
        }
        for tenant, amount in (("a", "1.10"), ("b", "2.20"))
    ]
    result = reconcile_events(rows)
    assert payout(result, "a", "same")["net_amount"] == "1.10"
    assert payout(result, "b", "same")["net_amount"] == "2.20"


def ordering_and_decimal_money():
    rows = [
        {
            "tenant_id": "t",
            "payout_id": "p",
            "event_id": "latest",
            "version": 9,
            "kind": "fee",
            "amount": "0.20",
        },
        {
            "tenant_id": "t",
            "payout_id": "p",
            "event_id": "credit",
            "version": 1,
            "kind": "credit",
            "amount": "0.30",
        },
        {
            "tenant_id": "t",
            "payout_id": "p",
            "event_id": "old",
            "version": 3,
            "kind": "reversal",
            "amount": "0.10",
        },
    ]
    current = payout(reconcile_events(rows), "t", "p")
    assert current == {
        "tenant_id": "t",
        "payout_id": "p",
        "net_amount": "0.00",
        "status": "fee",
    }


def rejection_and_input_safety():
    rows = [
        {
            "tenant_id": "t",
            "payout_id": "ok",
            "event_id": "1",
            "version": 1,
            "kind": "credit",
            "amount": "3.00",
        },
        {
            "tenant_id": "t",
            "payout_id": "bad",
            "event_id": "2",
            "version": "x",
            "kind": "credit",
            "amount": "?",
        },
    ]
    original = copy.deepcopy(rows)
    result = reconcile_events(rows)
    assert rows == original
    assert result["rejected"] == [{"index": 1, "reason": "invalid event"}]


def deterministic_order():
    rows = [
        {
            "tenant_id": "z",
            "payout_id": "2",
            "event_id": "2",
            "version": 1,
            "kind": "credit",
            "amount": "1",
        },
        {
            "tenant_id": "a",
            "payout_id": "1",
            "event_id": "1",
            "version": 1,
            "kind": "credit",
            "amount": "1",
        },
    ]
    result = reconcile_events(rows)
    assert [(item["tenant_id"], item["payout_id"]) for item in result["payouts"]] == [
        ("a", "1"),
        ("z", "2"),
    ]


for name, action in (
    ("tenant_scoped_identity", tenant_scoped_identity),
    ("ordering_and_decimal_money", ordering_and_decimal_money),
    ("rejection_and_input_safety", rejection_and_input_safety),
    ("deterministic_order", deterministic_order),
):
    check(name, action)

print(json.dumps({"checks": checks}, ensure_ascii=False))
