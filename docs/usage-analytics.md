# App usage and navigation insights

For the web and mobile developers. Run `alembic upgrade head` first (`l1c5a8e3b7d0`: two new tables).

These are product-analytics events kept by this platform (they are not the finance or review audit logs). They answer: which screens and features are used, by how many people, where people go next, where sessions end, how many errors.

## Sending events (the app)
`POST /api/v1/analytics/events` (signed in) `{session_id, platform, app_version, events: [...]}`, up to 50 per call, `202 {accepted, dropped, enabled}`.
- `session_id`: a random value per app launch. It is not the user id.
- `event_type`: `screen_view`, `tap`, `feature_used`, `search`, `error`; `screen` is the app's own screen name (`bookings/list`); `target` what was tapped or used (`book_button`).
- `properties`: up to 10 short values. **Send nothing the person typed** (search text, names, messages). Keys that look personal (email, phone, name, password, token, query, text, message ...) are dropped by the server as a safety net.
- `occurred_at` is optional; a time more than a day off the server's clock is replaced. Events in one call keep the order of the array.

## Privacy
- Events are stored with the person's id so "how many people" is exact. `PUT /analytics/consent {allowed:false}` makes the server drop their events from then on (`GET` shows the choice). `DELETE /analytics/me` deletes everything recorded about them. Put both in Settings.
- `ANALYTICS_ENABLED=false` switches collection off for everyone. Events older than `ANALYTICS_RETENTION_DAYS` (180) are removed by `POST /analytics/admin/purge`: **schedule it** (daily).
- Whether a consent screen is legally required for the markets you launch in is a decision for the business, not something this code settles.

## Reading (Super Admin)
- `GET /analytics/admin/summary?days=7`: events, people, sessions, errors, screens per session, top screens, top features, platform split, per-day trend.
- `GET /analytics/admin/navigation?days=7`: the most common screen-to-screen moves, entry screens and exit screens (from the latest 50,000 screen views).

## Not covered
Funnels, cohorts and retention curves, per-tenant views, and export to a warehouse or an analytics vendor. The event table is simple enough to export from when that is decided.
