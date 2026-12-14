# Scope status against the priority list (14 December 2026)

Honest status of each item, with where to look. "Built" means code and tests exist; it does not mean the client has approved it.

## Priority 1: payment gateway, tax, multi-currency
| Item | Status |
|---|---|
| Payment flow changes | Built and in use (Stripe, Razorpay, PayPal, Plaid, test gateway). "Complete the ongoing changes" is open-ended: send the specific remaining list |
| Product and service subscriptions | Built: plans per business (kind product or service), customer subscribe, billing cycles, retries, cancel at period end (`/billing/plans`, `/billing/subscriptions`) |
| Payment agreement, Enterprise Admin side | Built: versioned agreements, issue, sign with a stored PDF, supersede (`app/services/payment_agreements.py`) |
| Multi-currency | Built: charge, base and payout currencies, rates, per-currency reports, **per-currency settlement netting** (`docs/payments-api.md`, `docs/product-shipping-and-currency.md`). Finance still to confirm historical totals; payout vendor (Wise etc.) undecided (`docs/multi-currency-vendor-notes.md`) |
| Multi-account payments | Built as connected payout accounts per business (`payment_connections`) and saved methods. If "multi-account" means something else (one customer, several wallets?) say so |
| Tax integration and testing | Built: Stripe Tax plus manual rules, reports, 346 payment and tax tests. Provider choice for filing (Avalara etc.) open |
| Payments for individual physicians and other providers | Built: approval creates a one-person business with its own tenant, services, payments, invoices and settlements. Now also coaches, dietitians and other professions |
| Consultation payments with booking | Built: the booking holds its slot until paid; free-consultation allowance; tax and currency apply |
| Pending client approvals | Not code. List in `docs/provider-dashboard.md` section 5 |

## Priority 2: individual provider onboarding
| Item | Status |
|---|---|
| Business and Individual registration types | Onboarding form templates carry `registration_type` (enterprise, individual); individuals use the physician application flow (any profession) and become a one-person business |
| Existing tenant portal, no separate portal | Yes: same APIs, same roles |
| Separate configurable individual form | Country rules (`/physicians/countries`) and professions (`/physicians/professions`) configure what is asked; admin-managed |
| Admin portal access for individual providers | **Partly.** Approval gives the provider their own tenant and business, and the platform resolves it for them. The identity service must also give them the Enterprise Admin role (this repository cannot change a user's role): open item 1 in `docs/individual-physician-onboarding.md`. Without it the provider cannot create services or see bookings |
| Physicians, coaches, trainers, dietitians, nutritionists, other healthcare | **Built now** (professions) |
| Credential verification, KYC, approval | Built: documents, review queue, request changes, reject, **identity and credential check records (new)**, approve, suspend. No outside registry or KYC vendor |
| Approved providers list services | Yes |

## Priority 3: coaching and booking
Coaching section and approved providers: **public directory built now** (`/physicians/directory`). Scheduling, charges, payments, tax: built. Provider-patient communication and chat: built (`conversations`, provider assignment).

## Priority 4: notifications
Existing notification system fine-tuned: **placement top / bottom / screen** per notification, `action` for taps, dedicated screen endpoints (`/me/notifications`), and feedback-loop integration. `docs/feedback-loop.md`.

## Priority 5: customer feedback loop
Templates on the form-builder model, in-app pop-up rules, one-tap and 1 to 3 question forms, results, feedback / ideas / defects under Settings, gamification and rewards for contributions, usage and navigation insights with opt-out and erasure: all **built now** (`docs/feedback-loop.md`, `docs/feedback-and-defect-reports.md`, `docs/gamification-api.md`, `docs/usage-analytics.md`). Rewards are points and badges; redeemable rewards are not built.

## Priority 6: provider dashboard
Architecture, chart library recommendation, dashboard, patient insights at three levels of detail and the March 2027 readiness list: `docs/provider-dashboard.md`. **Integration with Kali's consumer health data is not built: it needs their answers (section 4 there).**
