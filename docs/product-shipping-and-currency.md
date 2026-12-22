# Product shipping, buyer location, display prices and tenant base currency

For the web and mobile developers. Paths start with `/api/v1`.

Deploy: **run `alembic upgrade head` first** (migration `f5c9a2e7b1d4`, three new columns). The new code does not work without them.

## Listing a product

`POST /products/` and `PUT /products/{id}` take three new optional fields:

| Field | Values | Meaning |
|---|---|---|
| `product_kind` | `physical` (default) \| `digital` | digital = available everywhere |
| `ships_globally` | `true` \| `false` | the question to ask the seller for a physical product |
| `shipping_countries` | `["IN","US"]` | needed when `ships_globally` is `false`. Names and 3-letter codes are accepted |

422 for an unknown country, `false` with no countries, or `true` with a list. Existing products are physical and ship everywhere.

## What a buyer sees

On `GET /products/`, `GET /products/{id}` and `GET /search/products`, say where the buyer is **now**:

- header `X-Country-Code: IN`, or query `?country=IN`;
- if the server has `GEO_COUNTRY_HEADER` set (e.g. `CF-IPCountry` behind Cloudflare), that detected country wins.

The lists then leave out physical products that do not ship there. The detail page still opens, with `ships_to_you: false`. With no
country, nothing is hidden. Sellers and Super Admins always see their whole catalogue.

The server does not look up IP addresses itself: either the CDN header or the app has to supply the country.

**Current country (2026-12-22).** `GET /auth/session` returns `data.current_country` (two letters or null) and `data.current_country_source`:
`ip` = the CDN's country for this request (needs `GEO_COUNTRY_HEADER`), `client` = the `X-Country-Code` the app sent, null = unknown. It is never the
country the account was created in. The countries for dropdowns: `GET /commerce/countries` (public). The currencies: `GET /currencies`.

## Prices in the buyer's currency

Add `?display_currency=USD`. Each product also returns `display_price`, `display_sale_price` and `display_currency`, converted with
the platform's exchange rates. These are for showing only: the charged amount is fixed by `POST /payments/quote`.

## Checkout

The **delivery address** decides, not the current location. 422 with `detail.code`:

- `PRODUCT_NOT_SHIPPABLE` (with `product_ids`);
- `SHIPPING_COUNTRY_REQUIRED` when the country in the address is not recognised and an item is limited to certain countries.

## Tenant base currency and bank account

- `POST /enterprises` and `PUT /enterprises/{id}` take `base_currency` (an enabled currency).
- The bank account is `payout_account` on `PUT /settlements/config`; send its `currency` too:
  `{"bank_name": "HDFC Bank", "account_last4": "4321", "holder": "…", "currency": "INR"}`.
- With the server setting `PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT=true` (default `false`), a product can be made `active` only when
  both exist and the currencies match. 422 `BASE_CURRENCY_REQUIRED` or `PAYOUT_ACCOUNT_REQUIRED`. Drafts are always allowed.

The account details are what the seller typed. Nothing checks them with a bank.

## Netting and the 7-day window (already there)

- A business's payments, refunds, commission and fees are netted into one settlement. `schedule` on `PUT /settlements/config` is
  `daily`, `weekly` or `monthly`.
- A payment becomes payable `hold_days` (default 7, `PUT /billing/policy`) after delivery, once the money has cleared.

## Not covered

- Paying out into per-currency sub-accounts. Settlement can now be netted in each currency without converting
  (`net_by_currency`, `payments-api.md` section 8), but the payout itself is still recorded by finance. The payout account is still one
  per business, and the choice of Wise or another provider is open (`multi-currency-vendor-notes.md`).
- Google Play subscriptions.
