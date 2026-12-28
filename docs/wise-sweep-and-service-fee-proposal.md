# Wise USD sweeping, buyer service fee and per-product commission: proposed contract

Reply to the frontend contract specification. **Since built: see [wise-service-fee-commission.md](wise-service-fee-commission.md), which is what the frontend should follow.** This file is the earlier proposal, kept for the reasoning.

## What exists today

| Area | State |
|---|---|
| Wise | No code, account connection or token |
| Buyer-facing service fee | Does not exist |
| Per-product commission | Does not exist. Commission is per Enterprise (`commission_percent` on `PUT /api/v1/settlements/config`), else a platform default (10% unless configured) |
| Netted payouts, settlement history, verify, CSV | Exists: `/api/v1/settlements...` |
| Platform payment policy | Exists: `GET`/`PUT /api/v1/billing/policy` (not `/finance/payment-policy`) |
| Checkout | Exists: `POST /api/v1/payments/quote`, `POST /api/v1/payments` (`Idempotency-Key`, up to 60 characters) |

## Corrections to the specification

1. **Order total.** `subtotal_amount` is already **after** the coupon discount; `discount_amount` is information only. The total will be
   `total_amount = subtotal_amount + service_fee_amount + tax_amount`, and likewise for `charge_total`. Subtracting the discount again would be wrong.
2. **Errors** are `{"detail": {"code", "message", ...}}`, not top-level. Many existing payment errors are still a plain sentence in `detail`. Existing quote codes are
   lower case: `quote_invalidated`, `quote_expired`.
3. **Refunds** return `amount` and `tax_refunded`. There is no `refunded_tax_amount` or `refunded_subtotal_amount`. We would add `refunded_service_fee_amount`.
4. **Timestamps** on existing money APIs are UTC **without** the `Z`. New fields will carry it; changing existing ones is a separate change.
5. **Tenant scope:** an Enterprise Admin who sends another tenant's `tenant_id` gets 403; it is not silently ignored.
6. **Pagination:** existing settlement and report APIs use `page` / `page_size`. The new list APIs below use `offset` / `limit` / `total` as requested.
7. Money is returned as decimal strings and IDs are UUIDs, as requested.

---

## Part 1: Wise sweeping

### Decisions

| Question | Answer |
|---|---|
| Architecture | **(A), one balance per currency, not per Enterprise** (team decision of 27 Dec 2026). One Invigor8 Health Wise Business account holds the platform's own money. Enterprises are paid by the netted 7-day settlement to their base-currency bank |
| Currencies | Balances of type `STANDARD` in a non-invested state. Target: USD only |
| Who sweeps | Super Admin only |
| Automatic sweeping | Not in the first version (proposed): Invigor8 Health decides when to sweep |

So these parts of the specification drop out: `enterprise_id` filters, the Enterprise `wise-account` APIs, `connect` / `refresh`, per-Enterprise sweep policy,
`/billing/wise-sweeps`, `pending_kyc`, and the sweep-policy APIs.

### Routes (Super Admin)

| Route | Purpose |
|---|---|
| `GET /api/v1/finance/wise/status` | `{configured, mode: "sandbox"\|"live", webhook_ready, warnings[]}`. No secrets |
| `GET /api/v1/finance/wise/accounts` | `{items, total}`, one item per currency balance |
| `GET /api/v1/finance/wise/accounts/{account_id}` | One balance |
| `POST /api/v1/finance/wise/sweeps/quote` | `{source_account_id, amount?}` (omit `amount` for all available) |
| `POST /api/v1/finance/wise/sweeps` | `{source_account_id, amount, quote_key}` with `Idempotency-Key` |
| `GET /api/v1/finance/wise/sweeps` | `status`, `source_currency`, `from`, `to`, `offset`, `limit` 1-100, `format=csv` |
| `GET /api/v1/finance/wise/sweeps/{sweep_id}` | One sweep |
| `POST /api/v1/finance/wise/sweeps/{sweep_id}/reconcile` | Refresh an unclear sweep |
| `POST /api/v1/finance/wise/sweeps/{sweep_id}/retry` | Only when `can_retry` is true |

Balance item: `id, currency, balance_type, available_amount, reserved_amount, total_amount, investment_state, actionable, ineligible_reason, last_synced_at`.
Wise has no "pending" or "held" amount, so those two fields are dropped.

Quote: `quote_key, source_currency, target_currency, source_amount, target_amount, exchange_rate, fee_amount, fee_currency, quote_expires_at, warnings[]`.
Wise locks a rate for 30 minutes.

Sweep: `sweep_id, status, wise_movement_id, source_currency, source_amount, target_currency, target_amount, fee_amount, exchange_rate, can_retry, retry_window_expires_at, created_at, updated_at`.

### Status values

`submitting`, `pending`, `completed`, `cancelled`, `reversed`, `failed`, `unknown` (sent, no clear answer: reconcile before anything else).

A conversion at Wise is a *balance movement*, not a transfer: its states are `PENDING`, `COMPLETED`, `CANCELLED`, `REVERSED`, its id is a number, and there is no
transfer id or "funds converted" step. So `quoted`, `processing`, `funds_converted`, `review` and `wise_transfer_id` are not used.

### Errors

403 `WISE_FORBIDDEN` · 404 `WISE_ACCOUNT_NOT_FOUND`, `WISE_SWEEP_NOT_FOUND` · 409 `SWEEP_QUOTE_EXPIRED`, `SWEEP_QUOTE_INVALIDATED`, `SWEEP_ALREADY_IN_PROGRESS`,
`DUPLICATE_IDEMPOTENCY_KEY` (same key, different request; the same request returns the first sweep) · 422 `INSUFFICIENT_BALANCE` (`available_amount`, `currency`),
`BELOW_MIN_SWEEP_AMOUNT`, `BALANCE_NOT_ACTIONABLE`, `UNSUPPORTED_CURRENCY` · 503 `WISE_UNAVAILABLE`, `WISE_NOT_CONFIGURED`, `WISE_RATE_UNAVAILABLE`.

### To confirm before this can be built

1. **Which country is the Wise Business account registered in?** Third-party sources (not Wise itself) say an India-registered account cannot keep foreign-currency
   balances: money is converted to INR automatically. If so, this design does not work. Please confirm with Wise.
2. **How does money reach Wise?** Buyers pay through Stripe or Razorpay, and today's automatic Enterprise payout is a Stripe transfer out of the Stripe balance.
   Decide which gateway payouts go to Wise, and how much stays at Stripe to pay Enterprises.
3. A Wise sandbox token. For an EU or UK account, personal tokens are restricted for some money actions; whether conversion is one needs a sandbox or live check.
4. The documentation read showed no way to fetch a single movement afterwards, so how `reconcile` works must be proven in the sandbox.

---

## Part 2: buyer service fee and per-product commission

### Decisions needed, with our recommendation

| Question | Recommendation |
|---|---|
| Fee shape | Percent plus fixed, optional min and max. Fixed, min and max in one currency, converted with the quote's rate. Off by default |
| Who can vary it | Platform default with per-`purchase_type` overrides. No Enterprise override or waiver in the first version |
| Which checkouts | `cart_order`, `service_order`, `event_order`, `training_order`, `custom`. Not `subscription_cycle` or `provider_verification` |
| Taxable | A setting. **Your tax adviser must say what it should be** |
| Refundable | A setting. When on, returned in proportion to the amount refunded |
| Commission precedence | product → Enterprise → platform default, separately for percent and fixed fee |
| `null` and `0` | **Only `null` means inherit. `0` means zero.** Treating 0 as inherit would make "no commission" impossible |
| Who edits commission | Super Admin only |
| Per-product fixed fee | Once per order line, not per unit. The existing per-Enterprise fixed fee stays per payment |
| Commission base | Item amount after coupon, before tax, without the service fee (the item amount is what is used today) |
| Services too? | Yes, products and services. Events and trainings keep the Enterprise rate |
| Gateway fee on the service fee part | The platform bears its share. Today the Enterprise's settlement carries the whole gateway fee |

### Routes

| Route | Who | Purpose |
|---|---|---|
| `GET`, `PUT /api/v1/finance/service-fee-policy` | Super Admin | The fee policy. A separate route because `PUT /billing/policy` replaces the whole policy, so a client that left the fee fields out would reset them |
| `GET`, `PUT /api/v1/finance/products/{product_id}/commission` | Super Admin writes; owning Enterprise Admin reads | `PUT {commission_percent, commission_fixed_fee}`; `null` clears to inherit |
| `GET /api/v1/finance/products/commission?enterprise_id=&offset=&limit=` | Same | For admin lists |
| Same two routes under `/finance/services/...` | Same | Services |

Commission fields are **not** added to the product APIs, which buyers can call.

Policy fields: `enabled, percent, fixed, currency, min, max, label, taxable, refundable, overrides{purchase_type: {...}}`.
Commission response: `product_id, commission_percent, commission_fixed_fee, effective_commission_percent, effective_commission_fixed_fee, commission_source`.

### Changes to existing APIs

* Quote and payment: `service_fee_amount`, `charge_service_fee`, `service_fee_breakdown`, `service_fee_refundable`. Saved on the payment, so a later policy change
  never alters an old order. A changed fee makes `POST /payments` answer 409 `quote_invalidated`.
* Receipts, invoices and `GET /api/v1/payment-reports/payments` show the same saved values.
* Settlements and CSV: per line `commission_percent`, `commission_amount`, `commission_source` (`mixed` for an order with different rates). The service fee is
  **left out of the Enterprise's gross and net** and shown to the platform.
* `GET /api/v1/settlements/config`: read-only `effective_buyer_service_fee_*`.
* Refunds: `refunded_service_fee_amount`.
* Errors: 403 `COMMISSION_OVERRIDE_FORBIDDEN`; 422 for a negative fee, more than 100%, `min > max` or an unsupported currency.

### A change in behaviour to note

Today commission is worked out **when the settlement runs**, from the rate at that moment, so changing a rate also changes orders already paid but not yet settled.
With per-product rates we recommend saving the rate on each order line **when the buyer pays**.

## Sources for the Wise behaviour

* https://docs.wise.com/guides/product/accounts/convert-from-balance-to-balance
* https://docs.wise.com/api-reference/balance/balancemovement
* https://docs.wise.com/api-reference/balance
* https://docs.wise.com/api-docs/guides/strong-customer-authentication-2fa/personal-token-sca
* https://www.xflowpay.com/blog/wise-business-account-india and https://www.winvesta.in/blog/businesses/wise-india-review-2026-features-fees-limitations-verdict (third party, India limits)
