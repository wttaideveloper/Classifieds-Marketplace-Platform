# Multi-currency accounts, app subscriptions and tax: vendor notes

Researched 10 December 2026 by web search. Much of what turned up is from third-party sites that disagree with each other, so treat
fees and coverage as leads to confirm with each vendor, not as facts.

## 1. Currency sub-accounts

**Suggested:** evaluate Wise Business first, with Airwallex as the comparison.

| | What the search found |
|---|---|
| Wise | REST API with balances, quotes, recipients and transfers, and a sandbox ([API reference](https://docs.wise.com/api-reference)). Batches of up to 1,000 transfers funded together ([Wise blog](https://wise.com/gb/blog/how-to-automate-high-volume-payouts-using-wise-business)). Full platform access reportedly needs a sales onboarding ([directory listing](https://apio.sh/apis/wise-platform)) |
| Airwallex | Multi-currency wallets. India-registered businesses reportedly go through its Singapore entity, with payouts to India over SWIFT ([comparison](https://www.skydo.com/compare/wise-alternatives)) |
| Stripe Connect | Already integrated for payouts. Sources conflict on which countries a platform can send to ([alternatives overview](https://kvytechnology.com/blog/ecommerce/stripe-connect-alternatives/)) |

Ask the vendor before building:

1. May a marketplace hold and pay out money that belongs to its sellers? This is a licensing question, not an API one.
2. Which of the ~10 currencies get their own receiving account details, in the country Invigor8 Health is registered in?
3. Can our payment gateways pay into those accounts in the same currency? If a gateway converts before paying out, the sub-account
   does not avoid the conversion.
4. Is API access to move money between balances available on the plan?

**Already done:** settlements can be netted per currency without converting (`net_by_currency`).

**Backend work once chosen:** a payout account per currency; a payout
adapter next to the Stripe one in `payment_payouts.py`; consolidation to the USD account as an audited manual action.

## 2. Google Play subscriptions

- Prices are set per country in Play Console, and Google handles tax in some countries
  ([pricing guide](https://pricepush.app/blog/google-play-iap-pricing-by-country)).
- Google sends Real-time Developer Notifications for purchase, cancellation and state changes; the server then reads the
  subscription from the Play Developer API ([Android docs](https://developer.android.com/google/play/billing/subscriptions)).
- Fees changed in 2026 and differ by region ([Google's announcement](https://android-developers.googleblog.com/2026/03/a-new-era-for-choice-and-openness.html)).

**Backend work:** an endpoint to verify a purchase token, a notification receiver, and recording these as subscriptions without
charging them through our gateways or adding our own tax on top. Needs the Play Console service account and the product IDs.

## 3. Tax service

**Suggested:** stay with Stripe Tax, which is already built here with a manual fallback (`taxation-stripe-tax.md`). The same backend
call serves the app and the website.

| | What the search found |
|---|---|
| Stripe Tax | Cheapest for a Stripe user; India coverage reported as partial ([comparison](https://beancount.io/blog/2026/10/21/sales-tax-software-compared-avalara-taxjar-stripe-tax-anrok-guide)) |
| Avalara | Broadest coverage including India GST; quote-based pricing ([comparison](https://www.stackfyi.com/guides/stripe-tax-vs-avalara-vs-taxjar-2026)) |
| TaxJar | Mainly US; weak for GST ([comparison](https://apiscout.dev/guides/best-tax-calculation-apis-2026)) |

Before finalising: test Stripe Tax with a real test key for each country Invigor8 Health sells in, and confirm who files the returns.
If India GST filing must be automated, get an Avalara quote. The manual rules already calculate CGST, SGST and IGST.
