# Payment gateway per business, multi-currency, training cross-links and seat holds

Status: implemented on branch `shree`, uncommitted. Tested on SQLite only (not PostgreSQL, staging, or a live Stripe/Razorpay account).
Deploy: `alembic upgrade heads` (new migration `y5a8b1c4d6f0`, nullable columns only).

## 1. Payment gateway per business

### GET / PUT `/api/v1/settlements/config`

New request field (Super Admin only; a business admin sending it gets 403):

| Field | Type | Meaning |
|---|---|---|
| `payment_gateway` | `"stripe"` \| `"razorpay"` \| `"test"` \| `null` | The gateway that takes this business's payments. `null` = none assigned (the platform default is used). `"test"` is refused in production. |

PUT returns **422** if the gateway's keys are not set on the server (e.g. `stripe cannot be assigned: STRIPE_SECRET_KEY is not set on the server`).
Keys are never sent through the API; they stay in the server environment.

New response fields:

| Field | Type | Meaning |
|---|---|---|
| `payment_gateway` | string \| null | Assigned gateway, or null |
| `effective_payment_gateway` | string | Gateway new payments of this business go to now |
| `payment_gateway_source` | `"enterprise"` \| `"platform_default"` | Assigned, or the global `PAYMENT_GATEWAY` |
| `payment_gateway_configured` | bool | Whether the server has the keys of the effective gateway |

### POST `/api/v1/payments` routing

- Gateway = the business's `payment_gateway`, else the global `PAYMENT_GATEWAY` (fallback when unassigned).
- The chosen gateway is stored on the payment (`provider`). Checkout, verify, webhooks, refunds and reconciliation follow the payment's own provider,
  so re-assigning a business never affects payments already started.
- If the gateway is not usable (keys removed), the payment is refused with **503**
  `Online payment is not available: the payment gateway assigned to this business (stripe) is not set up. Contact the platform team`.
  It is never silently sent to another gateway.
- A saved card works only with businesses on the same gateway (409 otherwise). `POST /payment-methods` takes an optional `provider`.
- Webhooks: `/payments/webhook/{stripe|razorpay}` is accepted whenever that gateway is in use or has keys (signature still checked).
- Gateway health (`GET /payments/gateway/status`): checks every gateway in use. A business admin sees the status of its own gateway (`source`);
  the Super Admin also gets `assigned_gateways`. the Super Admin gateway overview (payment reports) shows `assigned_businesses` per gateway.

## 2. Multi-currency

- Products, Services, Trainings, Events (create and update): `currency` may be **any currency enabled** in the catalog (`/currencies`).
  A disabled/unknown code → 422 listing the enabled currencies. **Omitted → the platform base currency.**
  - ⚠ Behaviour change: product/service create used to default to `USD`, training/event create to `INR`. Now all default to the base currency
    (INR unless changed with `PUT /currencies/base`). Please confirm with the client.
- Per-business currencies were already available: `PUT /api/v1/currencies/enterprises/{enterprise_id}` (`allowed_currencies`, `settlement_currency`).
- Hard-coded `"USD"`/`"INR"` fallbacks removed from payment payables (cart, event, service, training orders), cart, event options/walk-in, training checkout.
- Precision: payments, refunds and settlements use `Decimal` rounded to each currency's decimals (JPY 0, KWD 3, …).
  - Invoice PDF prints the stored rate exactly (no float).
  - Each settlement item stores `exchange_rate` (charge → payout, as used) and `fee_source` (`gateway` = reported fee converted, `estimated` = `GATEWAY_FEE_PERCENT`).
    Shown in settlement detail; the `/settlements/run` dry run shows `rates`.

## 3. Trainings

### Cross-links (each item)

`GET /api/v1/trainings/{id}/enrolments` and `GET /api/v1/trainings/{id}/orders`:

| Field | Type |
|---|---|
| `payment_id` | UUID \| null (the successful payment, else the latest attempt) |
| `invoice_id` | UUID \| null |
| `hold_expires_at` | ISO-8601 UTC (`2026-11-30T10:45:00Z`) \| null; set only while `pending_payment` / order `pending` |

Enrolments also get `order_id`; orders also get `enrolment_id`. `POST /trainings/{id}/checkout` returns the order with `hold_expires_at`,
`enrolment_id`, `payment_id`, `invoice_id` and `enrolment_status`.

### Seat hold

- A paid checkout (`TRAINING_CHECKOUT_REQUIRES_PAYMENT=true`, amount > 0) holds the seat for `TRAINING_PAYMENT_HOLD_MINUTES`
  (default **30, pending client confirmation**).
- When it runs out without payment: order `status`/`payment_status` = `expired`, enrolment `status` = `expired` (seat freed, waitlist promoted).
  Not expired while a payment is in flight (processing / authorized / review).
- Paying an expired order → 409 `The seat hold ran out before the payment. Check out again`.
- A payment that still succeeds after the hold ran out gets the seat back if there is room, otherwise it is flagged for refund.
- Approval-required trainings: the enrolment stays `pending_approval`; no hold timer.
- Expiry runs on checkout, enrolment, payment, the two lists, and the scheduled finance job `holds`.

## Open decisions
- Hold length (30 min) and the USD→base-currency create default.
- Enterprise Admins are not yet alerted about their own gateway's health (Super Admins are).
