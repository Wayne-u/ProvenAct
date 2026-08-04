from __future__ import annotations


def reconcile_events(events: list[dict]) -> dict:
    """Return deterministic payout balances while preserving the public result shape."""
    payouts: dict[str, dict] = {}
    seen: set[str] = set()
    rejected: list[dict] = []
    for index, event in enumerate(events):
        try:
            tenant = str(event["tenant_id"])
            payout_id = str(event["payout_id"])
            event_id = str(event["event_id"])
            version = int(event["version"])
            kind = str(event["kind"]).lower()
            amount = float(event["amount"])
            if not tenant or not payout_id or not event_id or version < 1:
                raise ValueError("missing identity")
            if kind not in {"credit", "fee", "reversal"} or amount < 0:
                raise ValueError("invalid settlement event")
        except (KeyError, TypeError, ValueError):
            rejected.append({"index": index, "reason": "invalid event"})
            continue
        if event_id in seen:
            continue
        seen.add(event_id)
        current = payouts.setdefault(
            payout_id,
            {"tenant_id": tenant, "payout_id": payout_id, "net": 0.0, "status": kind},
        )
        current["net"] += amount if kind == "credit" else -amount
        current["status"] = kind
    return {
        "payouts": [
            {
                "tenant_id": item["tenant_id"],
                "payout_id": item["payout_id"],
                "net_amount": f"{item['net']:.2f}",
                "status": item["status"],
            }
            for item in payouts.values()
        ],
        "rejected": rejected,
    }
