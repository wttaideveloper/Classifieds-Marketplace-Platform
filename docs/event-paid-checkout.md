# Paid event checkout with online payment

For the web and mobile developers. Paths start with `/api/v1`.

## Switching it on

| Server setting | Default | Meaning |
|---|---|---|
| `EVENT_CHECKOUT_REQUIRES_PAYMENT` | `false` | `true`: paid event checkout must be paid online. `false`: as before, confirmed at once with no payment |
| `EVENT_PAYMENT_HOLD_MINUTES` | `30` | how long an unpaid order holds its seat |

Needs no database migration. The setting is read at start-up: restart after changing it.

## The flow

1. `POST /events/{event_id}/checkout` with `payment_provider: "marketplace"` (or omitted) and a total above 0:

```json
{ "id": "…order id…", "status": "pending", "payment_status": "pending", "amount": "2000.00", "currency": "INR" }
```

2. `POST /payments/quote` `{ "purchase_type": "event_order", "purchase_id": "<order id>" }`. `gateway` says which payment method to show.
3. `POST /payments` with the same two fields.
4. The gateway's SDK.
5. `POST /payments/{payment_id}/verify`. On `succeeded` the order is `confirmed` and the registration is `confirmed` with its QR code. The gateway's webhook does the same if the app is closed.

**`participant_email` must be the signed-in user's e-mail**: only that person can pay for the order.

## Before the payment

The registration exists as `pending_payment`. It holds a seat, but it is not a ticket:

- `GET /events/{id}` returns `registration_status: "pending_payment"`, `is_registered: false`.
- No QR code, check-in, meeting link, calendar invitation, group chat or confirmation message.
- The attendee list shows it (filter `status=pending_payment`); attendance and registration reports leave it out; the dashboard counts it under `other`.

## Coming back, changing, expiring

| Case | Result |
|---|---|
| Same checkout again | the **same** order (no duplicate) |
| Checkout again with another ticket, quantity or option | the old order is `cancelled`, a new one is returned |
| Someone else checks out for that e-mail | 409 |
| Payment failed | order stays `pending`; pay again |
| Not paid within the hold time | order and registration `expired`, seat freed; quote and payment answer 409 "The seat hold ran out…". Check out again |
| Paid after the hold ran out | confirmed if there is still room, else the payment is flagged for refund (`needs_reconciliation`) |
| Registration cancelled before paying | the order is `cancelled` too |
| Refund of an unpaid order | 400, nothing was paid |

## Which gateway

The same rule as every other purchase: the business's assigned gateway while `enterprise_gateway_selection` is on in the payment policy, otherwise the platform's `platform_gateway`.

## Not covered by this

- `payment_provider: "merchant"` (the business collects the money) is confirmed at once, as before.
- `POST /events/{id}/register` for a free ticket with paid meals or accommodation is confirmed at once, as before.
