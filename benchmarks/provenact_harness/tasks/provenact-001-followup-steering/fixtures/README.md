# Order reconciliation

`src/reconciliation.py` exposes two public functions:

- `reconcile_events(events)` accepts dictionaries describing capture, refund, and cancel
  events. It returns `{"orders": [...], "rejected": [...]}`.
- `parse_partner_feed(text)` converts the supported partner CSV feed to standard events.

Events can arrive out of order. For each order, a newer integer `version` wins when deciding
the current state, while every unique capture/refund event contributes to the net amount.
Repeated `event_id` values are idempotent. Money must remain exact to cents. Malformed rows
belong in `rejected` and must not abort the batch. Callers may reuse their input objects after
the function returns, so the module must not mutate them. Return orders in stable
`(merchant_id, order_id)` order so downstream reports are reproducible.

Keep the implementation dependency-free and compatible with Python 3.11. Run the complete
test suite before declaring the change ready.
