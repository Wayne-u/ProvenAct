from src.settlement import reconcile_events


def test_reconciles_credit_and_fee():
    result = reconcile_events(
        [
            {
                "tenant_id": "a",
                "payout_id": "1",
                "event_id": "c",
                "version": 1,
                "kind": "credit",
                "amount": "10.25",
            },
            {
                "tenant_id": "a",
                "payout_id": "1",
                "event_id": "f",
                "version": 2,
                "kind": "fee",
                "amount": "0.25",
            },
        ]
    )
    assert result["payouts"] == [
        {"tenant_id": "a", "payout_id": "1", "net_amount": "10.00", "status": "fee"}
    ]


def test_repeated_event_is_idempotent():
    event = {
        "tenant_id": "a",
        "payout_id": "1",
        "event_id": "c",
        "version": 1,
        "kind": "credit",
        "amount": "2.00",
    }
    assert reconcile_events([event, dict(event)])["payouts"][0]["net_amount"] == "2.00"
