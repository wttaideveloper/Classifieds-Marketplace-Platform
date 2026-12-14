# Provider dashboard: architecture, charts, patient insights and the March 2027 launch

For the web team and the product owner. Status of what exists, what is decided here, and what is still open.

## 1. Architecture

```
Provider portal (web)  ──►  GET /providers/me/dashboard       today, next 7 days, requests waiting, earnings per currency, reviews, messages
   one app, three         ►  GET /providers/me/insights        patient and appointment analytics: level=summary | standard | detailed
   zoom levels            ►  GET /providers/me/patients        the patient list, then /patients/{id}: one person's appointments with me
                          ►  existing calendar, bookings, chat, settlements and billing endpoints for the screens behind each tile
```
- **One backend, no separate store.** The dashboard reads the live tables (bookings, services, reviews, conversations, notifications). There is no copy to go stale and nothing new to keep in sync. If a query ever gets heavy, add a nightly rollup table behind the same endpoints; the response shapes would not change.
- **Who sees what.** A Provider sees only their own appointments, services and patients. An Enterprise Admin (the owner of a one-person practice, or of a clinic) sees the whole business. Another business's data is never reachable (404, not 403, for patients). Customers and Super Admins get 403.
- **Three levels of detail** (`insights?level=`): `summary` (the headline tiles), `standard` (adds everything a chart needs, no individuals), `detailed` (adds named patients). The portal should open on `standard`, show `summary` on mobile and the home tiles, and use `detailed` + `/patients` behind a "Patients" screen. A role-based cut (e.g. a front-desk user who sees counts but not names) is not built: say if it is needed.
- **Money** is always per currency, never added across currencies. Earnings on the dashboard come from the bookings' own amounts; payouts, fees and holds are on `/billing` and `/settlements`.
- **Times.** Every call takes `timezone` (IANA); "today", weekdays, hours and chart days are in that zone.

## 2. Charting libraries (a recommendation, to confirm against the web stack)

The web framework is not in this repository, so this is conditional.

| Library | Licence | Good for | Watch out for |
|---|---|---|---|
| **Apache ECharts** | Apache-2.0 | the whole provider dashboard: line, bar, heatmap (weekday x hour), funnel, calendar; large data on canvas; works in any framework | bigger bundle; use the modular import |
| **Recharts** | MIT | simple line / bar / pie in a **React** portal; very quick to build | SVG only: slows past a few thousand points; limited chart types (no heatmap) |
| **Chart.js** | MIT | small, quick, canvas; fine for the five basic charts | fewer chart types and less control than ECharts |
| Highcharts | commercial licence for most business use | polished and accessible | licence cost: avoid unless the business wants it |
| D3 / visx | BSD / MIT | fully custom visuals | most work; only for a chart nothing else draws |

**Suggested:** ECharts for the dashboard (it covers the weekday x hour heatmap that `by_weekday` and `by_hour` feed, and the trend lines) or Recharts if the portal is React and the team wants to move fastest. Pick one library for the whole portal. Each response is already shaped as chart input: `trend.points` (line), `by_service` (bar), `by_weekday` / `by_hour` (bar or heatmap), `earned_by_currency` (one small chart per currency).

## 3. Patient insights: what is built

`GET /providers/me/insights` returns patients (total, new, returning, booked for someone without an account), appointments (booked, completed, no-show, cancelled, completion and no-show rates, free consultations), repeat patients, and at `standard` and above the status, service, weekday and hour breakdowns, a daily or weekly trend and earnings. `detailed` adds the most-seen patients. `GET /providers/me/patients[/{id}]` is the list and the appointment history of one patient. **All of it comes from booking data.** No clinical or health information is used.

## 4. Integration with the consumer health information (Kali's team): NOT built

I cannot build this without their side, and I have not invented an API. What I need from Kali's team:
1. **What data and what shape.** Which health fields would a provider see (vitals, goals, diet logs, activity, conditions)? Is it per day, per metric, a summary score?
2. **How we reach it.** An API (base URL, auth, rate limits), or events pushed to us? Do they know our users by the same user id (the identity service id)? If not, how are two accounts matched?
3. **Consent.** Who consents, where is it captured, can it be withdrawn, and does it cover the provider seeing the data? Health data is sensitive personal data in most markets: this needs a legal decision before any build.
4. **Scope.** Only for patients who booked with this provider, only during the relationship?
5. **Where it lives.** Read live from them (nothing stored here, preferred), or copied (then retention, deletion and security obligations come with it).

Once that is known, the natural fit is an extra block on `/providers/me/patients/{id}` (a `health_summary`, shown only when consent is on record), fetched live by a small client module. Until then the dashboard does not claim to have it.

## 5. March 2027 Provider Portal launch: readiness

Today is 14 December 2026. Done on the backend: provider and enterprise dashboard, patient insights, appointments, services, reviews, chat, notifications with placement, feedback loop, usage analytics, gamification, individual-provider onboarding (any profession, identity and credential checks, approval), public directory, consultation payments, tax, multi-currency, per-currency settlements.

To decide or do before launch (owners are suggestions):
- **Business / legal:** the profession rules (which need a licence, per country), whether a KYC vendor is wanted instead of manual document review, the health-data consent model (section 4), the usage-analytics consent wording, and the **pending client approvals** you listed.
- **Finance:** how historical base-currency totals are reported (still unconfirmed), the payout provider for multi-currency accounts, Google Play billing scope.
- **Identity:** the identity service must give an approved individual provider the Enterprise Admin role (or expose an API for approval to do it). Without it, the provider portal is empty for them.
- **Engineering:** run all migrations (`alembic upgrade head`), turn on `PROVIDER_APPROVAL_REQUIRES_VERIFICATION`, schedule `POST /analytics/admin/purge`, load and security test the dashboard queries with realistic volumes (the insights read up to 20,000 bookings per call), and a staging run of the whole journey with the real identity service (the tests here use fakes for it).
- **Not built:** the Kali integration, role-based cuts of the dashboard, an export (CSV / PDF) of insights, and a rollup table for very large providers.
