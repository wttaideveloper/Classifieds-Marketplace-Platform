# Taxation: Stripe Tax, tax classes, fallback, snapshots and reports

Status: implemented on branch `shree`, uncommitted. Tested on SQLite with a **fake** Stripe HTTP session only. Nothing has been run
against a real Stripe account, PostgreSQL or staging.
Deploy: `alembic upgrade heads` (new migration `z6b9c2d5e7a1`, after `y5a8b1c4d6f0`: nullable columns and one new table).

The existing manual engine (`/tax/rules`, versioned rules, CGST/SGST/IGST, exemptions, reverse charge) is kept. Stripe Tax is added in
front of it. **Until the Super Admin switches the provider to `stripe_tax`, checkout keeps using the manual rules exactly as before.**

## 1. Provider settings (Super Admin, i.e. the platform's finance side)

There is no separate Finance Admin role in this codebase, so these endpoints and the finance alerts go to Super Admins.

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/tax/provider-config` | Current settings, `stripe_key_set`, `stripe_key_mode`, `stripe_key_source`, `warnings` |
| `PUT /api/v1/tax/provider-config` | Change settings (only the fields sent change; audited) |
| `POST /api/v1/tax/provider-config/test` | Try one sample line before activating |

Settings:

| Field | Values | Notes |
|---|---|---|
| `provider` | `stripe_tax` \| `manual` | Default `manual` (see "Decisions needed") |
| `mode` | `test` \| `live` | Must match the Stripe key on the server (`sk_test_…` / `sk_live_…`), else 422 `stripe_mode_mismatch` |
| `fallback_policy` | `manual_fallback` \| `block_checkout` | What happens when Stripe Tax fails or times out |
| `timeout_seconds` | 2–30 | Default 8 |
| `registration_country`, `registration_state` | | Platform origin, used when a business has no tax profile |
| `registrations` | `[{country, state, type, number, valid_until}]` | India GSTIN, EU VAT, US states… An expiry within `TAX_REGISTRATION_EXPIRY_NOTICE_DAYS` (30) alerts Finance |
| `supported_countries` | `["IN","GB",…]`, `[]` = all | Any other customer country → 422 `unsupported_tax_country` |
| `require_tax_class` | bool | true: paid checkout of an item without `tax_class` → 422 `tax_class_missing` |
| `tax_codes` | `{tax_class: "txcd_…"}` | Override the Stripe tax code of a class |
| `quote_ttl_minutes` | 5–1440 | Default 30 |

**Keys:** the Stripe key is read from the server's `.env`: `STRIPE_TAX_SECRET_KEY`, else `STRIPE_SECRET_KEY`. It is never stored in
the database and never returned. Choosing `stripe_tax` without a key gives 422 `stripe_key_missing`.

**Test endpoint body:**
- `country`, `state`, `postal_code`, `address_line1`, `city`, `tax_class`, `amount`, `quantity`, `currency`, `is_business`, `tax_id`.
- `tax_exempt`: simulates an approved exemption certificate.
- `tenant_id`: uses that business's origin.
- `prices_include_tax`.
- `provider`: e.g. `stripe_tax` to try it before activating.
- `allow_fallback`: default false, so you see Stripe's own answer or error.

**Test endpoint response:** `ok`, `tax_source`, `provider`, `provider_mode`, `calculation_id`, `subtotal`, `tax_total`,
`grand_total`, `tax_exempt`, `reverse_charge`, `tax_lines`, `lines`, `warnings`, and `error` when it failed. Nothing is saved and
no alert is sent.

## 2. Tax classes on all four catalog modules

`tax_class` (string | null) is now on **Services, Events and Trainings**, as it already was on Products: in create, update and the
responses. An unknown class → 422 `invalid_tax_class`. Classes that existing manual rules use (`applies_to`) stay accepted, so older
products keep working.

`GET /api/v1/tax/classes` lists each class with its Stripe code and the item categories it is the default for:

| tax_class | Stripe code | Confirmed against Stripe's table | Default for |
|---|---|---|---|
| `standard_product` | `txcd_99999999` (General – Tangible Goods) | yes | products |
| `reduced_product` | **none yet** | – | |
| `professional_service` | `txcd_20060000` (Professional Services) | **no** | services, trainings |
| `event_ticket` | **none** (see the verification pass) | – | events |
| `digital_service` | `txcd_10000000` (General – Electronically Supplied Services) | yes | |
| `tax_exempt` | `txcd_00000000` (Nontaxable) | yes | |
| `zero_rated` | `txcd_00000000` (Nontaxable) | **no** (Stripe has no separate zero-rated code) | |

A class without a code cannot be priced by Stripe Tax. It is treated as a provider failure, so the fallback policy applies.
Finance must confirm or fill in these codes with `PUT /tax/provider-config` (`tax_codes`).

**Validation:** I implemented the "block paid checkout" option rather than "block publishing", because each module publishes
differently. With `require_tax_class: true`, a quote or payment for an item without a class gets 422 `tax_class_missing`. While it is
false, a missing class uses the module default above and the manual rules behave as before. In the manual engine, a `tax_exempt` or
`zero_rated` item is never taxed by the general rules.

## 3. Quote and payment (`POST /payments/quote`, `POST /payments`, `GET /payments/{id}`)

Both responses carry a `tax` object (amounts in the currency the customer pays in):

```json
{"tax_source": "third_party", "provider": "stripe_tax", "calculation_id": "taxcalc_…",
 "tax_lines": [{"name": "CGST", "tax_type": "GST", "rate": "9.0", "amount": "90.00", "taxable_amount": "1000.00",
                "jurisdiction": {"country": "IN", "state": "KA", "level": "state", "name": "India"}}],
 "tax_total": "180.00", "subtotal": "1000.00", "discount": "0.00", "grand_total": "1180.00", "currency": "INR",
 "tax_exempt": false, "reverse_charge": false}
```

- `tax_source` is `third_party`, `manual_fallback`, or `manual` (manual is the active provider).
- Stripe's calculation ids start with **`taxcalc_`** (not `tax_calc_`).
- The quote also returns `quote_expires_at` (UTC) and `quote_key`.
- `quote_expires_at` is the shorter of `quote_ttl_minutes` and Stripe's own expiry.
- Sending `quote_key` back on `POST /payments` is optional. It gives 409 `quote_expired`, or 409 `quote_invalidated` when the billing
  address, tax ID, currency, coupon or the tax itself changed since the quote. `POST /payments` always recalculates the tax.

**Sent to Stripe Tax:**
- Billing address: `country`, `state` as an ISO code (e.g. "Karnataka" → `KA`), `postal_code`, `line1`, `city`.
- Line items: line total, quantity, the class's tax code, and `tax_behavior` (inclusive or exclusive).
- Origin: the business's tax profile, else the platform registration.
- `customer_details.tax_ids`: only an **approved** GSTIN / VAT (`in_gst`, `eu_vat`, `gb_vat`).
- `taxability_override`: `customer_exempt` for an approved exemption certificate; `reverse_charge` for an approved registration
  across borders.

**Failure handling:**

| Situation | Result |
|---|---|
| Stripe Tax answered | `tax_source: third_party` |
| Stripe timed out or failed, policy `manual_fallback`, and manual rules cover the country | `tax_source: manual_fallback`, warning `tax_fallback_used:<code>`, logged, alert `tax_fallback_used` |
| Otherwise | **503** `{"code": "tax_calculation_unavailable", "retryable": …}`, logged, alert `tax_provider_failure` |
| Customer country not in `supported_countries` | **422** `unsupported_tax_country` |

Coded errors use `detail: {code, message, …}`.

## 4. Exemptions and B2B reverse charge

- `POST /tax/exemptions` takes `document_url` (an https link to the uploaded file; base64 is refused), `document_ref`, `issuer`
  and `details`.
- `PATCH /tax/exemptions/{id}` (approve / reject / revoke) can also record `valid_until`, `document_*` and `issuer`.
- An approved certificate gives `tax_exempt: true` and `tax_total` 0.00 in quotes and invoices, under both Stripe Tax and the manual rules.
- An approved registration of a business customer abroad gives `reverse_charge: true`.

## 5. Snapshots, invoices, refunds, reports

- **Payment** (`tax_details`): `provider`, `tax_source`, `calculation_id`, `provider_mode`, `tax_lines`, `tax_exempt`,
  `reverse_charge`, `fallback_reason`, `customer_tax` (tax ID, business flag, country/state), `merchant_tax` (registration),
  `calculated_at`, and the Stripe Tax transaction id/status.
- **Invoice** (`tax_snapshot`, also returned by `/invoices/{id}`): a copy of that snapshot taken at issue. Credit notes add
  `refund_id` and `tax_reversal_id`. Later rate changes never alter it.
- **Stripe Tax transaction:** recorded when a payment succeeds, through verify or the webhook.
- **Stripe Tax reversal:** a full refund gets `mode: full`; a partial refund gets `mode: partial` with `flat_amount` equal to the
  negative refunded total, including tax, in the payment's item currency. This sits alongside the existing proportional
  `tax_refunded` and the credit note.
- **Retries:** a failed record or reversal never fails the payment or refund. It is kept as `pending_retry` and the finance job
  `tax` sends it again, within Stripe's 90-day window for recording a calculation.
- **`GET /tax/history`:** new filters `tax_source`, `provider`, `state`, `tax_exempt`, `reverse_charge`. `tax_type` matches the type
  or the component name (CGST, SGST, IGST, VAT, SALES_TAX). Rows have `tax_source` and `provider`.
- **`GET /tax/reports`:** the same filters, plus `group_by` = `tax_source`, `provider`, `tax_exempt` or `reverse_charge`.
- Rows from before this change count as `manual`.
- **`GET /tax/provider-logs`** (Super Admin): `fallback_used`, `blocked`, `transaction_failed`, `reversal_failed`, with filters.

**Alerts (bell + push) to the Super Admins (Finance):**
- `tax_provider_failure` and `tax_fallback_used`: at most one per hour per kind of failure.
- `tax_registration_expiring`: once per registration and expiry date, from the finance job `tax`.

## Verification pass (2026-12-03)

**Stripe tax codes, checked against Stripe's own documentation** (codes are opaque strings: none was guessed):

| tax_class | Code | Status |
|---|---|---|
| `standard_product` | `txcd_99999999` General - Tangible Goods | **Confirmed** (word for word in Stripe's table) |
| `digital_service` | `txcd_10000000` General - Electronically Supplied Services | **Confirmed** |
| `tax_exempt` | `txcd_00000000` Nontaxable | **Confirmed** ("ensures no tax is applied") |
| `professional_service` | `txcd_20060000` Professional Services | **Not confirmed**: only seen in a summary of the table. Confirm with the check below, or pick a more specific code (Training, Medical Professional Services); Stripe's guidance when nothing specific fits is General - Services `txcd_20030000` |
| `zero_rated` | `txcd_00000000` Nontaxable | **Finance decision**: Stripe has no separate zero-rated code; Nontaxable gives 0 tax but does not distinguish zero-rated from exempt in reports and filings |
| `reduced_product` | none | **No code**: Stripe has no generic reduced-rate code; reduced rates come from specific product categories (food, books, children's clothing ...). Finance picks the specific code(s) |
| `event_ticket` | none | **No code**: Stripe's event admission codes (e.g. `txcd_50010001`) need a `performance_location` on every line and cannot be a default code; this platform does not collect one. Finance decides, e.g. General - Services `txcd_20030000` |

- **`POST /tax/provider-config/verify-codes`** (Super Admin): asks Stripe, read only with the server's own key
  (`GET /v1/tax_codes/{code}`), whether each configured code exists and what Stripe calls it. `GET /tax/classes` now returns `needs_confirmation`
  and a `note` per class.
- **Setting a code:** `PUT /tax/provider-config {"tax_codes": {"event_ticket": "txcd_..."}}`.
- **Until a class has a code:** a purchase of it is priced by the manual rules if they really cover it, otherwise refused (503), never priced at 0.00.

**Fixed in this pass:**
- **Fallback coverage:** the manual fallback used to count as covering a checkout whenever the country had any manual rule, so a product in a
  country with only service rules was priced at **0.00**. Now each line must be matched by a rule (or be legitimately untaxed); otherwise 503
  `tax_calculation_unavailable`.
- **Older product classes:** a product saved with an older free-text class ("standard", "General") that the platform never mapped is priced as the
  default for its kind, with warning `tax_class_unmapped:<name>`, instead of failing with `tax_code_missing`.
- **Tax preview tenant:** `POST /tax/calculate` ignored the caller's business: a business could name another business's tenant. A business now
  always calculates as itself (403 if it names another).
- **Class lookup:** the class check reads the rules table; if that table cannot be read it now accepts the canonical classes instead of failing the
  edit with a 500.

**Verified by test** (`tests/test_tax_verification.py`, `tests/test_listing_tax_class.py`):
- Each module (cart, service, training, event) sends its own `tax_class` and currency to Stripe Tax.
- A listing without a class uses the default of its kind.
- Exact decimals across a 3-decimal item currency (KWD) and a 0-decimal charge currency (JPY).
- Events, Trainings, Services and Products each validate, save and return `tax_class`.
- The calculator keeps the requested currency, accepts `tax_id: null`, and creates no payment, tax transaction, provider log or alert.
- The `registrations` array round-trips unchanged.
- A business cannot see, report on or calculate as another business.

## Decisions needed

1. **Default provider.** It stays `manual` until the Super Admin activates Stripe Tax. Making `stripe_tax` the default would block
   or alter every checkout on deploy before keys and registrations are set up.
2. **Stripe tax codes** for `reduced_product`, `event_ticket` (none yet), and `professional_service`, `zero_rated` (unconfirmed).
3. **Stripe account set-up.** Stripe Tax only collects tax where the **Stripe account** has registrations (otherwise
   `not_collecting`, surfaced as a warning). The `registrations` here are for our records and alerts; they are not pushed to Stripe.
4. **When to turn on `require_tax_class`.** Existing products, services, events and trainings have no class yet. Backfill first.
5. **Currency of the tax calculation.** Tax is calculated in the item currency and converted to the charge currency, as before.
   Stripe Tax records the transaction in the item currency.
6. **Unchanged endpoint.** `/tax/calculate` (the existing preview) still uses the manual rules only.
