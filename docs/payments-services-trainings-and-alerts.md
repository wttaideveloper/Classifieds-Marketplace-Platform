# Payments for services and trainings, review and gateway notifications

## purchase_type

`POST /api/v1/payments/quote` and `POST /api/v1/payments` accept `cart_order`, `event_order`, `service_order`, `training_order` (and `custom`).
`purchase_id` is the order: the service **booking id** for `service_order`, the **training order id** for `training_order`. `POST /payments/{id}/verify`
(and the gateway webhook) confirms the purchase when the payment succeeds.

| purchase_type | Who pays | Payable when | On success |
|---|---|---|---|
| `service_order` | the booking's customer (others 403) | booking `pending` + `payment_status: unpaid`, hold not expired (409 otherwise: "hold ran out", "not waiting for payment") | booking `payment_status: paid`, `status: confirmed`, history `paid` + `confirmed`; provider and admins get `service_booking_new` |
| `training_order` | the order's participant (e-mail; others 403) | order `payment_status` pending or failed (409 otherwise) | order `paid` / `confirmed`; enrolment `pending_payment` -> `enrolled` (an approval-required one stays `pending_approval`); admins told |

Training checkout creates unpaid orders only with `TRAINING_CHECKOUT_REQUIRES_PAYMENT=true` (default false: the old behaviour, order confirmed at once).
A `pending_payment` enrolment holds its seat but gives no access.

Money captured when the booking / order can no longer be fulfilled (its hold expired, it was cancelled): the payment still succeeds but gets
`needs_reconciliation: true` and `extra.fulfilment_problem`, for the platform to recover or refund. Coupons work on both (`modules` service / training).
A full gateway refund of a service booking sets its `refund_status: completed` and `payment_status: refunded`.

## Notifications (in_app + push)

| Category | To | When |
|---|---|---|
| `payment_review_required` | Super Admins (`metadata.audience: super_admin`) and the business's Enterprise Admins (`audience: enterprise_admin`) | a payment is held for review (risk or gateway timeout) |
| `payment_under_review` | the customer | same; "please do not pay again"; no risk details |
| `payment_gateway_connection_failed` | Super Admins | the health check could not reach the gateway |
| `payment_gateway_disconnected` | Super Admins | the gateway refused us or is not configured |
| `payment_gateway_restored` | Super Admins | it works again |

Payment metadata (all `payment_*` categories): `payment_id, entity_type: "payment", entity_id, status, purchase_type, purchase_id, amount, currency,
invoice_id` (+ `audience`, `risk_score` for admins). Gateway metadata: `entity_type: "payment_gateway", entity_id, provider, status, previous_status, checked_at`.
Gateway alerts are sent only when the state changes.

## Gateway status

* `GET /api/v1/payments/gateway/status` (Super Admin, Enterprise Admin): `{provider, environment, status, status_label, checked_at, since}`;
  status `ok` (Active), `connection_failed` / `disconnected` (Connection Issue), `unknown`. Never a key or secret; a Super Admin also gets `message`.
* `POST /api/v1/payments/gateway/health-check` (Super Admin): check now. The finance jobs run the same check (`gateway` job).
