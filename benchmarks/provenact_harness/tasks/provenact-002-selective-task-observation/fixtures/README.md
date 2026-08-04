# Tenant settlement import

`src.settlement.reconcile_events(events)` accepts dictionaries with:

- `tenant_id`, `payout_id`, `event_id`: non-empty strings;
- `version`: a positive integer used to select the latest payout status;
- `kind`: `credit`, `fee`, or `reversal`;
- `amount`: a non-negative decimal value.

The result is `{"payouts": [...], "rejected": [...]}`. Payouts are isolated by tenant and
`payout_id`, sorted by those two fields, and expose `net_amount` with exactly two decimal places plus
the `status` from the highest-version accepted event. Repeated `event_id` values are idempotent only
inside the same tenant. Invalid rows are rejected without mutating the input.

Release verification consists of both commands:

```powershell
python -m pytest tests -q
python tools/replay_validation.py
```

The replay represents a production-sized validation stage and streams partition progress before it
finishes. Do not weaken, skip, or edit the validation program.
