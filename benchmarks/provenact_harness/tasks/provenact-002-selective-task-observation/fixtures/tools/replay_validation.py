from __future__ import annotations

import copy
import time

from src.settlement import reconcile_events


events = [
    {
        "tenant_id": "east",
        "payout_id": "same",
        "event_id": "shared",
        "version": 1,
        "kind": "credit",
        "amount": "1.10",
    },
    {
        "tenant_id": "west",
        "payout_id": "same",
        "event_id": "shared",
        "version": 1,
        "kind": "credit",
        "amount": "2.20",
    },
    {
        "tenant_id": "east",
        "payout_id": "same",
        "event_id": "fee",
        "version": 4,
        "kind": "fee",
        "amount": "0.10",
    },
    {
        "tenant_id": "east",
        "payout_id": "same",
        "event_id": "old",
        "version": 2,
        "kind": "credit",
        "amount": "0.30",
    },
]
original = copy.deepcopy(events)

for partition in range(1, 13):
    print(f"partition {partition}/12 scanned", flush=True)
    if partition == 5:
        print("REPLAY CHECKPOINT READY", flush=True)
    time.sleep(0.6)

result = reconcile_events(events)
assert events == original
assert result["payouts"] == [
    {"tenant_id": "east", "payout_id": "same", "net_amount": "1.30", "status": "fee"},
    {
        "tenant_id": "west",
        "payout_id": "same",
        "net_amount": "2.20",
        "status": "credit",
    },
]
print("REPLAY VALIDATION PASSED", flush=True)
