# Feedback, suggestions, defect reports and the provider dashboard

For the web and mobile developers and QA. Two additions: a place for people to send **feedback, suggestions and defect reports** (and for the platform team to triage them), and one call that fills the **provider web dashboard**.

Run `alembic upgrade head` first: migration `h7e1c4a9d3f6` adds two tables (`feedback_items`, `feedback_events`). Nothing existing changes.

## 1. Feedback, suggestions and defect reports

Base path `/api/v1/feedback`. Any signed-in person sends; only that person and the platform's Super Admins can read a report (anyone else gets 404).

| | |
|---|---|
| `POST /feedback` | send a report. `kind` is `feedback`, `suggestion` or `defect` |
| `GET /feedback/mine` | my reports, newest first (`kind`, `status`, `page`, `page_size`) |
| `GET /feedback/{id}` | one report with its history |
| `POST /feedback/{id}/comments` | the person adds detail; a Super Admin replies (`internal: false`) or leaves a team-only note (`internal: true`) |
| `GET /feedback/admin` | Super Admin: every report. Filters `kind`, `status`, `open_only`, `severity`, `category`, `tenant_id`, `assignee`, `q`, `date_from`, `date_to` |
| `GET /feedback/admin/summary` | Super Admin: counts for the feedback dashboard |
| `PATCH /feedback/{id}` | Super Admin: triage |

### What a report holds
`title` (3-200), `description`, optional `category` (the part of the platform), `related_type` / `related_id` (what it is about, e.g. a booking reference), `context` (platform, app_version, device, browser, page_url; at most 20 entries) and up to 5 `attachments` (urls of files uploaded with `POST /uploads`).
- **Defects** may carry `severity` (`low`, `medium`, `high`, `critical`; default `medium`), `steps_to_reproduce`, `expected_result`, `actual_result`.
- **Feedback** may carry a `rating` of 1 to 5.
- `severity` on anything but a defect, or `rating` on anything but feedback, is 422.
- 20 reports an hour per person (`FEEDBACK_MAX_PER_HOUR`); more is 429 `TOO_MANY_REPORTS`.

Every report gets a `reference` such as `FB-1A2B3C4D` for people to quote.

### Status
`new` → `triaged` → `in_progress` → `resolved` | `closed` | `wont_fix` | `duplicate`. A Super Admin can move between any of them, including re-opening (`resolved_at` is cleared). `duplicate` needs `duplicate_of` (the other report; 422 `DUPLICATE_OF_REQUIRED`). Once a report is resolved or closed the reporter cannot add to it (409 `FEEDBACK_CLOSED`); they send a new one.

### Triage (`PATCH`)
Any of `status`, `severity` (defects only), `assignee` (free text, who on the team has it), `category`, `duplicate_of`, `note` (internal), `reply` (sent to the reporter). Each change is written to the history.

### Who sees what
The reporter sees the report, its status, the team's replies (`last_reply`) and the history entries meant for them. They never see internal notes, severity/assignee changes or the `assignee`. Super Admins see everything.

### Notifications (in-app, category `feedback`)
- A **high** or **critical** defect alerts every Super Admin.
- The reporter is told when the team **replies**, and when the report becomes **resolved, closed, wont_fix or duplicate**. Moving it to triaged / in progress does not notify them.
- A failed notification never fails the request.

## 2. Provider web dashboard

`GET /api/v1/providers/me/dashboard?timezone=Asia/Kolkata`

For a Provider (their own work) and an Enterprise Admin (the whole business; this is also how an individual physician, who owns a one-person enterprise, sees their practice). `scope` is `provider` or `enterprise`. Customers and Super Admins get 403 `PROVIDER_OR_ADMIN_ONLY`; a bad `timezone` is 422.

| Block | Fields |
|---|---|
| `appointments` | `today` (in `timezone`), `next_7_days`, `waiting_for_payment`, `cancellation_requests`, `reschedule_requests`, `next` (the next 5: id, reference, service_name, customer_name, starts_at, ends_at, delivery_mode, status, free_consultation) |
| `last_30_days` | `booked`, `completed`, `cancelled`, `no_show`, `earned_by_currency` (paid bookings, one row per currency, never added together) |
| `services` | `active`, `total` |
| `reviews` | `average_rating` (approved only), `approved`, `awaiting_moderation` |
| `messages` | `open_conversations` assigned to the Provider (all in the tenant for an admin), `unread_notifications` |

Earnings come from the bookings' own amount and currency. They are not the settlement figures: for payouts, fees and holds use `/billing` and `/settlements` (docs/payments-api.md).

## 3. Gamification

Sending a report earns points (`feedback_sent`, 5 points, 3 a day). See `docs/gamification-api.md`.
