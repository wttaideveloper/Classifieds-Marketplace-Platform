# Coupons / promo codes and the currency admin endpoints

Migration `w3e6f9a2c4d8` (tables `pay_coupons`, `pay_coupon_redemptions`, `pay_platform_settings`, `pay_merchant_currencies`). With no rows the
platform behaves exactly as before. Errors added here are `{"detail": {"message", "code", ...}}`.

## Coupons

### Admin (`/api/v1/coupons`, Super Admin or Enterprise Admin)

| Call | What |
|---|---|
| `GET /coupons?search=&scope=&state=&page=&page_size=` | List. `state`: active, inactive, scheduled, expired, used_up |
| `POST /coupons` | Create |
| `GET /coupons/{id}` | One |
| `PATCH /coupons/{id}` | Change (only what is sent) |
| `DELETE /coupons/{id}` | Soft delete; redemptions are kept |
| `GET /coupons/{id}/redemptions` | Where it was used: reserved, redeemed, released |

Super Admin: every coupon, platform-wide (`scope: platform`, optionally `tenant_ids`) or for one business (`scope: enterprise` + `tenant_id`).
Enterprise Admin: only their business's coupons; what they create is always an enterprise coupon of their business.

```json
POST /api/v1/coupons
{"code": "SAVE10", "name": "Launch offer", "discount_type": "percent", "value": "10", "max_discount": "500", "currency": "INR",
 "min_order_amount": "300", "modules": ["product", "service"], "starts_at": "2026-12-01T00:00:00", "ends_at": "2027-01-01T00:00:00",
 "usage_limit": 1000, "per_customer_limit": 1}
```

Response adds `id`, `scope`, `tenant_id`, `state`, `times_redeemed`, `is_active`, `created_by_role`, `created_at`, `updated_at`.
Rules: codes unique platform-wide, stored upper case (409 `DUPLICATE_CODE`); percent at most 100; a fixed discount needs `currency`;
the code of a used coupon cannot change (409 `COUPON_IN_USE`). Every change is written to the finance audit log.

### Checkout

`POST /api/v1/payments/quote` and `POST /api/v1/payments` accept `"coupon_code": "save10"` (any case).

* The discount comes off **before tax**: every line's price is lowered by the same share, tax is worked out on the rest.
* One coupon per order. Not for `custom` payments.
* Quote adds `discount_amount` (item currency), `charge_discount` (paid currency), `coupon: {code, discount_type, value}`.
* Payment adds `coupon: {code, discount_type, value, discount_amount, charge_discount}`; `charge_total` is after the discount.
* A retry keeps the coupon of the failed attempt.

Errors (422): `COUPON_NOT_FOUND` (unknown, inactive or deleted), `COUPON_NOT_STARTED`, `COUPON_EXPIRED`, `COUPON_NOT_APPLICABLE` (module or business),
`COUPON_MIN_ORDER`, `COUPON_LIMIT_REACHED`, `COUPON_CUSTOMER_LIMIT`, `COUPON_FULL_DISCOUNT` (would make the order free).

Usage limits: creating a payment locks the coupon row and **reserves** the use; it becomes **redeemed** when the payment succeeds and **released**
after a full refund. A reservation whose payment failed, was cancelled or expired stops counting by itself.

## Currency admin

| Call | Who | What |
|---|---|---|
| `PUT /api/v1/currencies/base` `{"code": "USD"}` | Super Admin | Base currency for everything from now on; past records keep theirs. Rates for the new base are fetched, or derived from the current rates; otherwise 503 `RATES_UNAVAILABLE` (`missing`) and nothing changes. Returns `{base_currency, previous_base_currency, changed, rates_added, method, pinned_rates_not_carried}` |
| `GET /api/v1/currencies/rate-provider` | Super Admin | `{provider, api_url, refresh_minutes, max_age_hours, source}` |
| `PUT /api/v1/currencies/rate-provider` | Super Admin | `provider`: frankfurter or manual (manual stops the automatic refresh); `refresh_minutes` 5-1440; `max_age_hours` 1-720; `api_url` https |
| `GET /api/v1/currencies/enterprises/{enterprise_id}` | Super Admin, or the Enterprise Admin of it | `{enterprise_id, tenant_id, allowed_currencies, settlement_currency, base_currency}` |
| `PUT /api/v1/currencies/enterprises/{enterprise_id}` | Same | `allowed_currencies` (null or [] = all active), `settlement_currency` (the payout currency, same setting as `PUT /settlements/config`) |

A quote or payment in a currency the business does not allow: 422 `CURRENCY_NOT_ALLOWED` (`allowed_currencies`).

The base currency and the rate provider live in `pay_platform_settings`, read through a per-worker cache (30 s) that falls back to
`PAYMENT_BASE_CURRENCY` / `EXCHANGE_RATE_API_URL` / `EXCHANGE_RATE_MAX_AGE_HOURS` when nothing was saved.

## Defaults chosen (confirm or change)

1. Enterprise Admins can create coupons for their own business.
2. Discount before tax; one coupon per order.
3. A fixed or capped amount in another currency is converted at the current rate.
4. A full refund gives the use back; a partial refund does not.
5. A coupon that would make the order free is refused (`COUPON_FULL_DISCOUNT`) until zero-value checkout exists.
6. A discount reduces what the business is paid, platform coupons included.
7. The base currency can be changed at any time; it affects new records only.
8. `allowed_currencies` limits what customers **pay** in; Enterprise Admins set their own; providers: Frankfurter (ECB) or manual.
