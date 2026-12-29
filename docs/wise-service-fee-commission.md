# Wise sweeping, buyer service fee and commission per product

As built. OpenAPI for the new routes: [wise-service-fee-commission.openapi.json](wise-service-fee-commission.openapi.json). All paths are under `/api/v1`.
Everything is **off until the Super Admin sets it**: with no policy saved, checkout totals are unchanged and no Wise call is made.

## Platform Admin settings

| Setting | Where | Default |
|---|---|---|
| `wise_account_country` | `PUT /finance/wise/settings` | null: read from the connected Wise profile |
| `wise_target_sweep_currency` | same | null: the currency of the account country (USD only for a US account) |
| `wise_funding_mode` | same | `manual` (the other value: `gateway_settlement`) |
| `unsupported_countries` | same | `["IN"]` |
| `buyer_service_fee_taxable` | `PUT /finance/service-fee-policy` | `false` |

- **Unsupported countries** (the list, or Wise's own eligibility answer): `status.sweeps_supported = false`, `unsupported_reason = MULTI_CURRENCY_NOT_SUPPORTED`,
  balances come back `actionable: false`, and a quote or sweep answers 422 `SWEEPS_UNSUPPORTED`. Nothing is sent to Wise.
- **`wise_funding_mode` is a record only.** It moves no money and does not change where Stripe or Razorpay pay out; set Wise's bank details in their dashboards.
  Automatic Enterprise payouts are Stripe transfers from the Stripe balance, so enough must stay there.

## Server setup

1. `alembic upgrade head` (revision `y6f0d4b8c3e5`: new columns default to 0 and three new tables; no data is changed).
2. For Wise only: `WISE_API_TOKEN`, `WISE_PROFILE_ID` (optional when the token has one business profile), `WISE_MODE=sandbox|live`, optional `WISE_API_BASE_URL`.
   Leave the address empty: the paths are Wise's versioned ones (`/2026Q4/...`), and an address that is only a host gets the version added.
   The token stays on the server and is never returned or logged.

## Wise routes (Super Admin; 403 `WISE_FORBIDDEN`)

| Route | Notes |
|---|---|
| `GET /finance/wise/status` | Always answers. `configured`, `reachable`, effective country and currency with their source, `sweeps_supported`, `unsupported_reason`, `warnings`. `webhook_ready` is false |
| `PUT /finance/wise/settings` | Only what is sent changes; null goes back to reading from Wise |
| `GET /finance/wise/accounts`, `/accounts/{account_id}` | `currency`, `status=active|not_actionable`, `offset`, `limit`. One balance per currency; there are no per-Enterprise accounts |
| `POST /finance/wise/sweeps/quote` | `{source_account_id, amount?}` → `quote_key` (≤30 minutes, one use) |
| `POST /finance/wise/sweeps` | `{source_account_id, amount, quote_key}` + `Idempotency-Key` header (≤60). 201 |
| `GET /finance/wise/sweeps`, `/sweeps/{sweep_id}` | `status`, `source_currency`, `from`, `to`, `offset`, `limit`, `format=csv` |
| `POST /finance/wise/sweeps/{sweep_id}/retry` | Only an unclear sweep, within 30 minutes, with the same Wise idempotency id |
| `POST /finance/wise/sweeps/{sweep_id}/reconcile` | `{outcome, note, wise_movement_id?}`: record what Wise shows. Nothing is sent |

**Sweep status:** `submitting`, `pending`, `completed`, `cancelled`, `reversed`, `failed`, `unknown`.
`unknown` means Wise gave no clear answer. The money may or may not have moved, so that balance cannot be swept again until it is retried or reconciled.
A `pending` sweep also stays open until reconciled: there are no webhooks, and Wise documents no way to read a movement back.

**Errors:** `WISE_NOT_CONFIGURED` / `WISE_UNAVAILABLE` / `WISE_RATE_UNAVAILABLE` (503), `WISE_ACCOUNT_NOT_FOUND` / `WISE_SWEEP_NOT_FOUND` (404),
`SWEEPS_UNSUPPORTED` / `BALANCE_NOT_ACTIONABLE` (both with `reason`), `INSUFFICIENT_BALANCE` (`available_amount`, `currency`), `UNSUPPORTED_CURRENCY`,
`WISE_REJECTED`, `INVALID_AMOUNT`, `IDEMPOTENCY_KEY_REQUIRED`, `INVALID_WISE_SETTINGS` (422), `SWEEP_QUOTE_EXPIRED`, `SWEEP_QUOTE_INVALIDATED`,
`SWEEP_ALREADY_IN_PROGRESS` (`sweep_id`, `sweep_status`), `DUPLICATE_IDEMPOTENCY_KEY`, `SWEEP_NOT_RETRYABLE`, `SWEEP_NOT_RECONCILABLE` (409).

Not included: automatic sweeping, webhooks, a minimum sweep amount.

## Buyer service fee

`GET` / `PUT /finance/service-fee-policy` (Super Admin): `enabled`, `percent`, `fixed`, `currency`, `min`, `max`, `label`, `buyer_service_fee_taxable`, `tax_class`,
`tax_supplier_country`, `tax_supplier_state`, `refundable` (default true), `purchase_types`.

- Charged on `cart_order`, `service_order`, `event_order`, `training_order`, `custom`. Never on subscriptions or provider verification.
- Percent of the item amount after coupon and before tax, plus `fixed`, clamped to `min` / `max`.
- **Total = subtotal + service fee + tax.** Quote and payment responses add `service_fee_amount` (item currency), `charge_service_fee`, `charge_service_fee_tax`,
  `service_fee_breakdown`, `service_fee_refundable`; `tax.service_fee` carries it too. Show the fee as its own checkout line.
- A quote taken before the fee changed answers 409 `quote_invalidated`. A payment already made keeps its fee.
- The invoice has its own fee line. `GET /settlements/config` shows the Enterprise `effective_buyer_service_fee_*` and `buyer_service_fee_taxable`.
- The fee is never part of an Enterprise payout, and no commission is taken on it. The gateway fee is shared in proportion.
- **Refunds:** refundable → returned in proportion (`refunded_service_fee_amount` on the refund). Not refundable → `refundable_amount` excludes it.
- **Tax:** when `buyer_service_fee_taxable` is true the fee is taxed by the platform's own tax rules (not Stripe Tax, not the Enterprise's tax profile).
  Rules conditioned on `intra_state` / `inter_state` need `tax_supplier_country` / `tax_supplier_state`. A quote warns
  `service_fee_taxable_but_no_tax_rule` when no rule matched.

## Commission per product and service

`GET /finance/products/commission`, `GET|PUT /finance/products/{product_id}/commission`, and the same under `/finance/services/`.
Super Admin writes (403 `COMMISSION_OVERRIDE_FORBIDDEN` otherwise); the owning Enterprise Admin reads. Buyers cannot see it.

- Precedence: product / service → Enterprise → platform default. `null` inherits, `0` is zero.
- A product / service fixed fee is charged once per order line. The Enterprise fixed fee is charged once per payment when any line has none of its own.
- **Behaviour change:** rates are saved on each payment when it is made. Changing a rate (including the Enterprise's) no longer affects payments already made.
  Payments made before this release are settled at the current rate, as before.
- Settlement items add `service_fee`, `commission_percent`, `commission_source`, `commission_lines`; the CSV export adds the first three.
