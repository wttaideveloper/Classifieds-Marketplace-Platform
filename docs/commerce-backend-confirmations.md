# Commerce backend: answers to the remaining items

Checked against the code on branch `shree` on 2026-12-27. Staging and production were not checked. Paths start with `/api/v1`.

**Since that check, four things were fixed** (in the branch, not deployed): the gateway health check crash, the missing notification on automatic Stripe transfers, the missing publishable key on `POST /payments`, and a `409` guard on switching off a currency with unpaid money.

## Summary

| # | Item | State |
|---|---|---|
| 1 | Wise sub-accounts and USD sweep | **Not built.** A plan only |
| 2 | Base currency and payout bank | Partly built |
| 3 | Netting and settlement | Built, with gaps |
| 4 | Exchange rates | Built, with gaps |
| 5 | Shipping rules | Built |
| 6 | Location filtering | Built; the proxy setup needs care |
| 7 | Commission | Basic version only. No buyer-facing fee |
| 8 | Tax and gateways | Built, with gaps |

## Decisions relayed on 2026-12-27, against the code

| Decision | Today |
|---|---|
| Invigor8 Health's own funds move through a Wise Business account, one sub-account per selling currency | **Not built**: no Wise client, balances or mapping |
| Daily sales and commissions netted | A settlement nets whatever is eligible when it runs; a `daily` or `weekly` schedule can be set |
| Payouts to Enterprises on a 7-day cycle | `weekly` schedule exists. Separate from it, each payment is held `hold_days` (7) after fulfilment, so money can take about two weeks. Automatic running is off by default |
| Paid to the Enterprise's `base_currency` bank account | Only masked bank values are stored, so there is nothing to send a bank payout to yet. Automatic transfer goes to Stripe Connect |
| Invigor8 Health decides when to sweep each currency into the USD account | **Not built** |
| Enterprise sets `base_currency` and must link a bank account in it to sell products | Built, **off by default** (`PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT=true`); products only |

## Open problems found while checking

1. **A commission change applies to past sales.** The rate is read when the settlement runs, not when the payment is made. A refund also uses the current rate.
2. **Some payments never settle by themselves.** Only shop orders, service bookings and subscription cycles record fulfilment automatically. Events, trainings and custom payments wait until a Super Admin records it (`PUT /billing/payments/{id}/evidence`). Razorpay and PayPal payments also need the funds marked as cleared the same way.

## 1. Wise sub-accounts and USD sweep

Nothing exists in code: no Wise client, balances, mapping or sweep. See `enterprise-payout-bank-and-wise-plan.md`.

- Switching off a currency (`PATCH /currencies/{code}`): `409` for the base currency, and `409` with `detail.code` `CURRENCY_HAS_UNSETTLED_BALANCE` (plus `unpaid_payments`, `open_settlements`) while money in it has not been paid out to a business.
- Super Admin only for balances and sweeps: agreed as the rule when built.

**Proposed sweep flow (not built, not agreed; depends on what Wise allows):** manual trigger by a Super Admin first; get a quote (rate, fee, estimated USD, expiry); confirm it with an `Idempotency-Key`; statuses `quoted`, `submitted`, `completed`, `failed`, `unknown`, `expired`; retry only when the outcome is known to have failed; errors `403`, `409 quote_expired`, `409 insufficient_balance`, `502` for Wise failures.

## 2. Base currency and payout bank

- **One bank account per business**, not one per currency. It is `payout_account` on `PUT /settlements/config`.
- **No locking.** `base_currency` and the settlement currency can change after products and orders exist. There is no `409`.
- **No bank-field schema** endpoint, and **no bank verification status**.
- Masking: a value with more than 6 digits is refused (`422`), except under the keys `ifsc`, `swift` and `routing`. So a full IBAN is refused. The saved values are returned on `GET` (not write-only).
- Updates **replace the whole** `payout_account` object. There is no partial update.
- Linking is optional. Only with `PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT=true` (default off) is it needed to put a **product** on sale.
- **No payout-rail field.** `effective_payment_gateway` says who collects money, not how the business is paid. Stripe Connect is started with `POST /billing/gateway-connections/stripe`.

## 3. Netting and settlement

**What is netted**
- Payments from all gateways, mixed in one settlement. A settlement has **no `gateway` or `payout_method` field**.
- Automatic transfer works only if every payment in it was collected through Stripe or Plaid. A mixed settlement must be paid by hand.
- `net = gross − refunds − commission − gateway fees − fixed fees`.

**Timing (all UTC)**
- A payment becomes eligible 7 days (`hold_days`, configurable) after fulfilment, once funds have cleared. So the "7 days" is a hold on each payment, not a fixed 7-day cycle.
- There is no fixed cutoff. A run takes everything eligible at that moment.
- Schedules are `daily`, `weekly` (0 = Monday) or `monthly` (day 1 to 28). Jobs run every 10 minutes by default, so a daily run happens soon after 00:00 UTC (05:30 IST).
- **Automatic running is off by default** (`settlement_mode: manual` in `PUT /billing/policy`).
- Negative or below-minimum totals roll into the next run. **There are no opening or closing carry-over fields.**

**Format and screens**
- Money is a decimal string, rounded half-up to the currency's decimals.
- Statuses: `pending`, `processing`, `paid`, `failed`, `review`, `cancelled`. `on_hold` is listed in reports but nothing sets it.
- Filters: `GET /settlements?status&tenant_id&date_from&date_to&page&page_size` (up to 200).
- CSV: `GET /settlements/{id}/export` and `GET /payment-reports/settlements?format=csv`. No PDF statement.
- Actions: `/settlements/{id}/pay`, `/fail`, `/cancel`. Hold is a per-business switch, not per settlement.
- A `failed` settlement cannot be retried: cancel it and its payments join the next run. `/billing/payout-attempts/{id}/retry` is only for a transfer with an unknown outcome, within 5 hours.
- Enterprise Admin: sees only its own. Another business's settlement is `404`; pay, fail, cancel and run are `403`.
- Notification: "Payout sent", when a Super Admin marks it paid or a Stripe transfer succeeds. None for failures.

## 4. Exchange rates

- **Charged currency** is `currency` sent on the quote or payment, otherwise the item's own currency. `?display_currency=` and the saved preference are display only.
- Quote fields: `item_currency`, `charge_currency`, `exchange_rate`, `rate_updated_at`, `base_currency`, `base_total`, `quote_expires_at`, `quote_key`. **The rate source is not returned.**
- Product responses have `display_currency`, `display_price`, `display_sale_price` only. No rate or timestamp.
- **Drift:** send `quote_key` on `POST /payments`. A changed amount gives `409 quote_invalidated`; an old quote gives `409 quote_expired` (30 minutes by default). **Without `quote_key`, the customer is charged at the current rate with no warning.** The `409` message mentions billing or tax even when only the rate moved.
- Missing or stale rate at checkout: `503` with a text message and no error code. For display, a missing rate gives `display_price: null`; stale rates are still shown.
- Unsupported currency: `422`. Currency the business does not accept: `422 CURRENCY_NOT_ALLOWED`.
- Supported currencies and decimals: `GET /currencies`.
- Admin: `GET`/`PUT /currencies/rate-provider` (refresh frequency, maximum age, default 48 hours), `POST /currencies/rates/refresh`, pinned manual rates.

## 5. Shipping rules

- `product_kind`: `physical` (default) or `digital`. `422` for `ships_globally: false` with no countries, `true` with a list, or an unknown country.
- A digital product with a country list is **not rejected**; the list is ignored.
- **`product_kind` does not lock** after orders exist.
- Older products: physical, ship everywhere.
- Trainings, Services and Events have no shipping rules.
- Country list: `GET /commerce/countries` (public).
- Errors: `422` with `detail.code` `PRODUCT_NOT_SHIPPABLE` or `SHIPPING_COUNTRY_REQUIRED`, plus `product_ids`. Checked at **cart checkout only**; adding to the cart is not blocked.

## 6. Location filtering

- Priority: the CDN header named in the server's `GEO_COUNTRY_HEADER`, then `X-Country-Code`, then `?country=`.
- **Which header staging and production send is a deployment question.** The setting is empty by default. `CF-IPCountry` is the example for Cloudflare.
- **Risk:** if that setting is on and the Next.js server calls the API through the CDN, the CDN reports the frontend server's country, and it wins over whatever you forward. That would need a backend change.
- Resolved country and source: only on `GET /auth/session` (`current_country`, `current_country_source`: `ip`, `client` or `null`). **Not in catalog or search responses.**
- Unknown country: nothing is hidden. Checkout always uses the delivery address.
- **No `Vary` or `Cache-Control` header** is set on catalog responses. Do not cache them in Next.js or a CDN: they differ by country, and `is_wishlisted` differs by user.
- QA: with `GEO_COUNTRY_HEADER` unset, send `?country=GB` or `X-Country-Code: GB`. With it set, use a VPN.

## 7. Commission

- Scope: a platform default (`PLATFORM_COMMISSION_PERCENT`, 10, server setting only) and a per-business override. Nothing per product, category or currency.
- Formula: percent of the pre-tax amount, plus an optional fixed fee per payment. No caps and no effective dates.
- Refunds: commission is returned in proportion. Gateway fees and the fixed fee are not.
- **"Platform service cost" is a seller-side deduction.** There is no buyer fee on quotes or invoices.
- Super Admin sets it with `PUT /settlements/config`; history is in `GET /finance/audit`. Enterprise Admin reads `effective_commission_percent` on `GET /settlements/config`.
- Gateway fee: each settlement line has `fee_source`: `gateway` (actual) or `estimated`.

## 8. Tax and gateways

**Which status endpoint:** both, for different screens.

| Endpoint | Who | Gives |
|---|---|---|
| `GET /finance/gateway-status` | Super Admin | Setup: per gateway `active`, `configured`, `mode` (`test`, `live`, `unknown`, `null`), `webhook_secret_set`, `publishable_key_set`, `webhook_url`, `webhook_events`; plus `warnings` |
| `GET /payments/gateway/status` | Super Admin, Enterprise Admin | Health: `status` is `ok`, `connection_failed`, `disconnected` or `unknown` |

There is **no** `enabled`, `mixed` or `unconfigured` mode, list of missing key names, or `last_webhook_at`.

**Tax**
- `tax` on the quote: `tax_lines` (rate, amount, jurisdiction), totals, `provider`, `tax_source` (`manual_fallback` is the fallback flag), `tax_exempt`, `reverse_charge`. Inclusive or exclusive is `prices_include_tax` on the quote.
- Standalone: `POST /tax/calculate`.
- Business buyer: `billing.is_business` and `billing.tax_id`.
- Without `billing.country`, the business's country is used, then the platform default.
- Errors: `422 unsupported_tax_country`, `422 tax_class_missing`, `503 tax_calculation_unavailable`. **There is no separate incomplete-address error.**

**Keys and live switch**
- Checkout values come from the API (including the Stripe publishable key), so no frontend rebuild is needed.
- The payment policy's gateway overrides the server's `PAYMENT_GATEWAY`.

| Gateway | Server settings | Also needed |
|---|---|---|
| Stripe | `STRIPE_SECRET_KEY`, `STRIPE_PUBLISHABLE_KEY`, `STRIPE_WEBHOOK_SECRET` | Register the webhook from `gateway-status` |
| Razorpay | `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` | For international cards, ask Razorpay to enable them on the account |
| PayPal | `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET`, `PAYPAL_WEBHOOK_ID`, `PAYPAL_SANDBOX=false` | |
| Plaid | `PLAID_CLIENT_ID`, `PLAID_SECRET`, `PLAID_ENVIRONMENT=production`, `PLAID_STRIPE_ACH_ENABLED=true`, `PLAID_COUNTRY_CODES` | Stripe keys too |

Also set `ENVIRONMENT=production` and `PUBLIC_API_BASE_URL`.

**Plaid is bank payments only** (US dollar bank debits through Stripe). It has nothing to do with tax.

## Decisions needed

1. **Payout route:** will Enterprises be paid through Wise, through Stripe Connect, or both (for example by country)?
2. **Bank accounts:** one per business, or one per currency?
3. Should base and settlement currency lock once there are orders?
4. Should commission be fixed at the time of payment?
5. Is any buyer-facing platform fee wanted?
6. Should events and trainings count as fulfilled automatically (for example, when they end)?
