# Enterprise payout currency and bank setup; Wise Business plan

## 1. What exists today (no new endpoints needed)

During Enterprise onboarding the frontend can save the currency and payout bank with calls that already exist. None of it blocks creating a product.

1. `PUT /api/v1/currencies/enterprises/{id}` sets the currencies customers may pay in and the settlement (payout) currency. It is the same setting as `PUT /api/v1/settlements/config` `currency`.
2. `POST /api/v1/enterprises/me/setup` accepts an optional `base_currency`.
3. `PUT /api/v1/settlements/config` saves `payout_account`: `{bank_name, account_last4, holder, currency, ifsc | swift | routing}`. **Only masked values are accepted**: a full account number (more than 6 digits) is refused with 422. The platform never stores a full bank account number; the actual payout destination lives at the gateway (Stripe Connect external account).

`GET /api/v1/settlements/config` now also returns, so the onboarding screen can show a "payout account" state:

| Field | Meaning |
| --- | --- |
| `payout_account_configured` | a bank is on file (holder, bank name or last four saved) |
| `bank_currency` | `payout_account.currency`, upper case, or null |
| `base_currency` | the Enterprise's base currency, if set |
| `payout_matches_base_currency` | true / false when both exist, otherwise null |

Product creation is never blocked. Only when `PRODUCT_SELLING_REQUIRES_BANK_ACCOUNT=true` is a product refused *when put on sale* (422 `BASE_CURRENCY_REQUIRED` / `PAYOUT_ACCOUNT_REQUIRED`) until a base currency is chosen and the bank account is in that currency.

## 2. Wise Business: multi-currency sub-accounts and USD consolidation (plan only, nothing built)

I did not integrate Wise. There is no Wise code, no account and no API token here, and the Wise documentation pages I tried to read did not give usable detail, so **the points below come from general knowledge of Wise and must be checked against Wise's current API docs and a conversation with Wise before any design is final.**

What the platform has that a Wise design would plug into:

- `net_by_currency` (platform policy and per business): settlements are made per currency with nothing converted, so one pending settlement exists per payout currency. Without it everything is converted into the business's payout currency.
- `MerchantSettlement` (one row per business, period and currency), `SettlementConfig.payout_account`, and `payment_payouts.py` (today only Stripe transfers).

Questions to settle first:

1. **Whose money moves through Wise?** (a) The platform pays businesses out of its Wise balances (a payout rail, replacing or complementing Stripe transfers); or (b) each business has its own Wise account and the platform only records it. Wise's platform / partner products and what our account type is allowed to do differ; this decides everything else.
2. **Per-currency balances.** Wise Business can hold a balance per currency. A design: one platform balance per payout currency we support, funded from card / gateway payouts, and a payout = a Wise transfer from that balance to the business's bank (needs a recipient per business and currency).
3. **USD consolidation.** Money collected in several currencies is converted into USD (Wise balance-to-balance conversion with a quote) on a schedule, and the conversion rate and fee are recorded next to the settlement. This is separate from `net_by_currency`: `net_by_currency` decides *which currency a business is paid in*; consolidation decides *where the platform holds its own funds*. The finance reports would need both the original-currency and USD view.
4. **Operational facts needed from Wise:** API access and sandbox, strong customer authentication for transfers (some actions need a person's approval or a registered key), webhooks for transfer state, per-currency limits and fees, supported corridors for the businesses' countries (India, US ...), and compliance requirements for paying third parties.

Rough build order once decided: (1) `WiseClient` (profiles, balances, quotes, recipients, transfers, webhooks) behind a setting, with a fake in tests like the Stripe gateway; (2) recipient per business + currency created from the payout account details at payout time (full account details collected only at that moment, never stored); (3) a payout provider choice per business in the settlement flow next to Stripe; (4) a consolidation job that converts balances into USD and records a `conversion` row; (5) reconciliation of Wise transfers against settlements; (6) reports.

Not done and why: no vendor decision, no credentials, and the money-moving parts need finance, compliance and Wise to confirm before code.
