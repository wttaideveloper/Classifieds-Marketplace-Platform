# Product shipping, buyer location, display prices and tenant base currency

For the web and mobile developers. Paths start with `/api/v1`.

Deploy: **run `alembic upgrade head` first** (migration `f5c9a2e7b1d4`, three new columns). The new code does not work without them.

## What buyers can see and buy (2026-12-28)

Buyers (not signed in, or customers) get only products with `status: "active"`:

| Route | A draft or inactive product |
|---|---|
| `GET /products/`, `GET /search/products` | left out, also from `total`; `?status=draft` returns nothing |
| `GET /products/{id}` | 404 `{"detail": "Product not found"}` |
| `POST /cart`, `PATCH /cart/items/{id}`, `POST /cart/checkout` | 400 `{"detail": "Product is not available"}` (it can still be removed) |

The seller sees their own drafts and inactive products on the list, details and search; the Super Admin sees all. `publish_status` plays no part:
**only `status: "active"` puts a product on sale, and a new product is `draft` unless the form sends `status`.** Check before deploying:

```sql
SELECT status, count(*) FROM products WHERE is_deleted = false GROUP BY status;
```

## Countries a product is available in

One rule for physical and digital products: **available in every country unless the seller listed some.**

| Field | Values | Meaning |
|---|---|---|
| `product_kind` | `physical` (default) \| `digital` | what is sold; it does not change where |
| `ships_globally` | `true` \| `false` | `true` = every country |
| `shipping_countries` | `["IN","US"]` | ISO 3166 two-letter codes (names and 3-letter codes are accepted and converted) |

### Admin web: Create and Edit Product

Dropdown values: `GET /commerce/countries` (public) → `{"items": [{"code": "IN", "name": "India"}, …]}`.

`POST /products/` or `PUT /products/{id}`, selected countries:

```json
{ "ships_globally": false, "shipping_countries": ["IN", "US"] }
```

All countries:

```json
{ "ships_globally": true }
```

- Edit screen: prefill from `shipping_countries` and `ships_globally` in `GET /products/{id}`.
- A `PUT` without either field keeps what is saved. `"shipping_countries": []` means every country, so require one selection if "all" is not intended.
- 422 for an unknown country, `ships_globally: false` with no countries, or `true` with a list.

### Mobile: list, details and search

Send the country the user is in, on `GET /products/`, `GET /search/products` and `GET /products/{id}`: header `X-Country-Code: IN`, or query
`?country=IN`. If the server has `GEO_COUNTRY_HEADER` set (e.g. `CF-IPCountry` behind Cloudflare), that detected country wins.

`GET /api/v1/products/?country=IN` and `GET /api/v1/search/products?query=kit&country=IN` (same shape, other product fields unchanged):

```json
{
  "items": [
    { "id": "58e35b9a-…", "product_name": "India only kit", "price": 1000.0, "currency": "INR",
      "ships_globally": false, "shipping_countries": ["IN"], "ships_to_you": true }
  ],
  "pagination": { "total": 1, "page": 1, "page_size": 20, "total_pages": 1 }
}
```

Products not available in the country are left out, and `total` counts only what is left.

`GET /api/v1/products/{id}?country=US` for that product → **404**:

```json
{ "detail": { "code": "PRODUCT_NOT_AVAILABLE_IN_COUNTRY", "message": "This product is not available in your country.", "country": "US" } }
```

A product that does not exist is still `{"detail": "Product not found"}`.

- **No country, or a code that is not a country (`XX`): nothing is hidden.** `?country=` takes exactly two letters (`IND` is a 422).
- Signed-in sellers and Super Admins see their whole catalogue on the list and details. Search filters whenever a country is sent.
- Wishlist and cart are not filtered; checkout checks the delivery address.

**Current country (2026-12-22).** `GET /auth/session` returns `data.current_country` (two letters or null) and `data.current_country_source`:
`ip` = the CDN's country for this request (needs `GEO_COUNTRY_HEADER`), `client` = the `X-Country-Code` the app sent, null = unknown. It is never the
country the account was created in. The countries for dropdowns: `GET /commerce/countries` (public). The currencies: `GET /currencies`.

## Prices in the buyer's currency

Add `?display_currency=USD`. Each product also returns `display_price`, `display_sale_price` and `display_currency`, converted with
the platform's exchange rates. These are for showing only: the charged amount is fixed by `POST /payments/quote`.

## Checkout

The **delivery address** decides, not the current location, for digital products with a country list too. 422 with `detail.code`:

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

## Deploy note (2026-12-28)

No new migration for the country rules. A digital product used to ignore a saved country list; it now applies it. Check for any before deploying:

```sql
SELECT id, product_name, shipping_countries FROM products WHERE product_kind = 'digital' AND shipping_countries IS NOT NULL;
```

## Not covered

- Paying out into per-currency sub-accounts. Settlement can now be netted in each currency without converting
  (`net_by_currency`, `payments-api.md` section 8), but the payout itself is still recorded by finance. The payout account is still one
  per business, and the choice of Wise or another provider is open (`multi-currency-vendor-notes.md`).
- Google Play subscriptions.
