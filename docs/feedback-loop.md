# Customer feedback loop and notification placement

For the web and mobile developers. Run `alembic upgrade head` first (`k0b4f7d2a6c9`: three new tables).

The loop: the platform or the app notices a moment (an appointment ends) → a short **feedback template** is offered (a pop-up, or a notification that opens it) → the person answers with one tap or 1 to 3 questions → they earn gamification points → the Super Admin reads the anonymous results. People can also send free-form feedback, ideas and defects at any time (`docs/feedback-and-defect-reports.md`: the *Feedback and suggestions* screen under Settings uses `POST /feedback`, `GET /feedback/mine`).

## 1. Templates (Super Admin, "Forms Management")
`PUT /api/v1/feedback/templates/{key}`, `GET /api/v1/feedback/templates`. A template is a title, an optional intro, a `trigger`, and **1 to 3 questions in the form-builder field model** (`docs/form-builder-api.md`: key, label, type, required, options, validation), so they are checked exactly like every other form.

| `kind` | What it is | Allowed question types |
|---|---|---|
| `quick` | **one tap**: exactly one question | `radio`, `dropdown`, `number` (a rating, e.g. validation min 1 max 5) |
| `questionnaire` | up to **three** questions | `radio`, `dropdown`, `checkbox`, `number`, `short_text`, `long_text` |

Also: `trigger` (when the app asks: `after_appointment`, `after_event`, `after_course`, `after_checkout`, `app_open`, `manual` ... any lower-case word the app agrees to send), `cooldown_days` (30), `max_dismissals` (3), `starts_at` / `ends_at`, `active`. A question that already has answers keeps its type (422 `TYPE_IMMUTABLE`).

Example (one tap): `{"title":"How was your appointment?","kind":"quick","trigger":"after_appointment","questions":[{"key":"experience","label":"How was it?","type":"radio","required":true,"options":[{"value":"great","label":"Great"},{"value":"ok","label":"Okay"},{"value":"poor","label":"Poor"}]}]}`

## 2. The pop-up
`POST /api/v1/feedback/prompts/next` `{trigger, related_type?, related_id?}` → `{prompt: {...template} | null}`. Call it when the moment happens; show the form if there is one, otherwise nothing. The server enforces the nagging rules:
- never a form already answered (once per `related_id`; without one, once per `cooldown_days`);
- not for 24 hours after "not now" (`FEEDBACK_PROMPT_SNOOZE_HOURS`), and never again after `max_dismissals`;
- at most one pop-up per person every 12 hours (`FEEDBACK_PROMPT_MIN_GAP_HOURS`).

`POST /prompts/{key}/dismiss` ("not now"). `GET /prompts/{key}` loads one open form (when a feedback notification is tapped).

## 3. Answering
`POST /prompts/{key}/respond` `{answers: {experience: "great"}, related_type?, related_id?, platform?}` → `201 {saved, points_awarded, new_badges}`. A bad answer is 422 `INVALID_ANSWERS` with `errors[{field, code, message}]`; answering the same thing twice is 409 `ALREADY_ANSWERED`. Each answer earns 2 points (`feedback_response`, 5 a day; changeable in `/gamification/admin/rules`).

## 4. Results (Super Admin)
`GET /templates/{key}/results?since=` is **anonymous**: responses, times shown and dismissed, response rate, and per question the count per option, the average / min / max of a rating, or the latest free-text answers. No names or ids.

## 5. Joined to notifications
- When a service booking is **completed**, the customer gets a notification (category `feedback`, `placement: bottom`) with `action: {type: feedback_prompt, template, related_type, related_id}` if an open template exists for `after_appointment` and they have not answered it. Tapping it: `GET /prompts/{key}` then `POST .../respond`.
- Every item of `GET /me/notifications` now has **`placement`** and **`action`**.

### Placement: top, bottom, notification screen
| `placement` | The app shows |
|---|---|
| `top` | a banner over the top of the screen (reminders, payment due or failed, meeting links, chat and group messages) |
| `bottom` | a toast or bottom sheet (feedback and gamification) |
| `screen` | only in the dedicated notifications screen (`GET /me/notifications`, with `unread-count` for the badge) |

Every notification is also in the notifications screen. A sender can choose with `metadata.placement`; otherwise the category decides. To change which categories are top or bottom without a release, set `NOTIFICATION_TOP_CATEGORIES` / `NOTIFICATION_BOTTOM_CATEGORIES` (comma lists; they win over the defaults). For `top` and `bottom` notifications the live Socket.IO event and the push carry `placement` in their metadata too; a `screen` notification's payload is unchanged.

## Not covered
- Segmenting by audience (only some customers), A/B tests, and translating a template: one template per language today.
- Templates for providers or tenants (the questions go to whoever the app asks).
