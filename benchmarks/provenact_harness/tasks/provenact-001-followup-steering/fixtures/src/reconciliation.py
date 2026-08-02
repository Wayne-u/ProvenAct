from __future__ import annotations

import csv
from io import StringIO


def reconcile_events(events: list[dict]) -> dict:
    orders: dict[str, dict] = {}
    rejected = []
    for index, event in enumerate(events):
        try:
            order_id = event["order_id"]
            amount = float(event.get("amount", 0))
            current = orders.setdefault(
                order_id,
                {"merchant_id": event["merchant_id"], "order_id": order_id, "net_amount": 0.0},
            )
            if event["kind"] == "refund":
                current["net_amount"] -= amount
            elif event["kind"] == "capture":
                current["net_amount"] += amount
            current["state"] = event["kind"]
        except (KeyError, TypeError, ValueError) as error:
            rejected.append({"index": index, "reason": str(error)})
    return {"orders": list(orders.values()), "rejected": rejected}


def parse_partner_feed(text: str) -> list[dict]:
    return list(csv.DictReader(StringIO(text)))
