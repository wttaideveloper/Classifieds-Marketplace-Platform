# Calendar sync, virtual meetings and Enterprise forms: fixes and answers (30 December 2026)

Base path of every route below: `/api/v1`. The calendar fixes were tested against fake calendar servers only: no real Apple, Zoho, Google or Zoom account was used.

## 0. Deploy

1. Run `alembic upgrade head` (new revision `b9c3a7f1e5d2`).
2. Each business presses **Resync** once.
3. Duplicate calendar entries created before this release are **not** removed automatically (their ids were not kept). Delete them by hand.

## 1. Calendar sync issues

| Issue | Likely cause (from the code, not reproduced on the real service) | Change |
|---|---|---|
| Resync creates duplicates (25 created, 0 updated) | An entry flagged missing was written again without first trying to update it; a changed or reconnected calendar left the old copy | Every existing entry is updated first and looked for in the other calendars. A changed calendar **moves** the entry |
| Rescheduling not reflected in Apple Calendar | A flagged entry was skipped from then on | A flagged entry is still looked for and updated; the flag clears itself when the event is there |
| `missing_externally` although the event exists | The server can store an event under its own file name | The stored name is kept, and an entry can be found again by its UID |
| Meeting link update duplicates the entry | Same CalDAV causes | Fixed with the above |
| Zoho returns 501 | `https://calendar.zoho.in` is not a CalDAV address. 501 was treated as "server busy" | 501 now means "no calendar at this address" and the standard CalDAV paths are tried |

**Zoho:** `https://calendar.zoho.in/principals/` answers with a CalDAV sign-in request. A signed-in connection has **not** been tested (no Zoho account).
The user needs their data centre's domain (`.in`, `.com`, ...), and an app-specific password with two-factor sign-in.
See [Zoho CalDAV setup](https://www.zoho.com/calendar/help/setup-caldav-sync.html) and [autodiscovery](https://www.zoho.com/calendar/help/autodiscovery-setting-for-caldav-sync.html).

With Google, two entries are still expected when the **meeting** account differs from the calendar account, or the chosen calendar is not the primary one
(the Meet meeting is itself a calendar event).

## 2. Calendar sync clarifications

**Are bookings made while sync was paused written on resume?** No. "Paused" means a custom calendar switched off, or a connection that needs reconnecting.
New bookings get no entry. After switching on or reconnecting, run Resync (an entry is also written when that booking, event or training next changes).
While switched off, existing entries are still updated and removed; while a reconnect is needed, nothing is written.

**Range of Resync.** From now to now + `days` (default 60, maximum 366): appointments that are confirmed, in progress or awaiting cancellation, published events
and their sessions, and training sessions and lessons. Nothing already over is written (changed in this release).

**Externally deleted entries.** Marked `missing_externally`, admins are told once, and it is never recreated on its own.
`POST /calendar-sync/items/{id}/retry` or Resync recreates it.

**Calendar changed or reconnected.**

| Case | Existing entries |
|---|---|
| Another calendar chosen in the same account | Each moves on its next change or on Resync |
| Same account reconnected | The calendar chosen before is selected again; entries are updated in place |
| Another account or provider | New entries are written there; the old ones stay |
| Disconnected | Entries stay in the external calendar |

**Idempotent?** Yes for calendar entries: fixed event names and ids per provider, one write at a time per listing on a server, and one stored row per entry.
Retrying a request or a Resync does not add copies. For meetings see section 3 (Zoom is the exception).

**Same for Services, Events, Event Sessions, Training, Training Sessions?** Yes, they go through one sync path. A standalone training live session has no delete route.

## 3. Virtual meetings

| Question | Current behaviour |
|---|---|
| Zoom token refresh | Automatic before expiry. **Fixed:** two requests refreshing at once could disconnect a healthy account |
| Zoom reconnection | A refused refresh sets `reconnect_needed` and notifies once. A refused meeting call (401) only fails that link. **Changed:** reconnecting puts failed links back into the retry job |
| Duplicate generation | A second request returns the existing meeting or `in_progress: true`. Google and Teams repeat safely. If Zoom does not answer, there is no automatic retry: check Zoom, then press Retry |
| Rescheduling | Events, sessions, trainings and one-to-one bookings keep the same link. A group-slot booking moves to the new slot's meeting (new link); an empty old one is deleted |
| Rescheduling, gap | If the provider refuses the time update, it is only logged: the meeting keeps the old time there. Not retried |
| Cancellation | The meeting is deleted (a shared slot only when empty). **Best effort:** if the delete fails or the account is disconnected, the link is removed in IHP but the meeting stays alive at the provider |
| Access revocation | A cancelled attendee no longer sees the link in IHP, but anyone who already has it can still join. There are no per-attendee links, and Zoom meetings are created with no waiting room |
| Shared link per slot | One per slot when the service allows more than one participant, created on a confirmed booking when automatic creation is on |
| Failed automatic generation | Retried every 10 minutes, up to 5 attempts, except an unanswered Zoom create. Links skipped because no provider was connected need **Generate** |

The retry job runs in production by default. On other environments set `MEETING_JOBS_ENABLED=true`.

## 4. Additional meeting requirements: feasibility and proposed contracts

**Nothing in this section is built.** Vendor limits and licence rules have to be confirmed with a real account of each.

### 4.1 More meeting providers
**Feasible, one adapter per provider** (not configuration only): connect, create, update, delete, and optionally account limits.
Pasting a link by hand already works with any provider today. We need the names of the providers wanted.

Proposed: `provider` becomes any registered key instead of a fixed list, and `GET /meetings/providers` adds per provider:

```json
{ "key": "webex", "label": "Webex", "auth_type": "oauth",
  "features": { "update": true, "cancel": true, "idempotent_create": false, "capacity": false, "webinar": false, "transcripts": false } }
```

`auth_type: "api_key"` providers would add `PUT /meetings/providers/{provider}/credentials` (write-only).

### 4.2 Transcripts stored in IHP
**Feasible with conditions.** The two tables exist (encrypted text); nothing fills or returns them yet.

| Provider | Condition (to be proven with a real account) |
|---|---|
| Teams | Meetings must be created as calendar events (today's cannot supply transcripts): extra permission, every Teams business reconnects |
| Google Meet | A Workspace edition with transcription; Google deletes entries after 30 days |
| Zoom | Cloud recording with audio transcript on the business's plan |

Proposed contract:

| Route | Who | Body / answer |
|---|---|---|
| `PUT /meetings/transcripts/settings` | Enterprise Admin | `{enabled, retention_days, readers: "admins" \| "admins_and_host" \| "attendees"}` |
| `PUT /meetings/transcripts/consent` | Each participant | `{resource_type, resource_id, granted, notice_version}` |
| `GET /meetings/transcripts?resource_type=&resource_id=` | Per `readers` | `{items: [{id, provider, language, started_at, ended_at, status, delete_after}]}`; `status`: `pending`, `available`, `unavailable`, `failed` |
| `GET /meetings/transcripts/{id}?page=&page_size=` | Per `readers` | `{segments: [{position, speaker, start_ms, end_ms, text}], total}` |
| `POST /meetings/transcripts/{id}/fetch` | Enterprise Admin | Try the provider again |
| `DELETE /meetings/transcripts/{id}` | Enterprise Admin | Remove now |

Every read is audited; a job fetches soon after the meeting and deletes after `delete_after`.

**Decisions needed first:** who may read; whose consent is needed and what happens if one refuses; retention period; whether participants may ask for deletion;
whether AI use needs separate consent.

### 4.3 Meeting and webinar capacity
Built today: meeting creation is blocked (422 `CAPACITY_EXCEEDS_PROVIDER_LIMIT`) when the listing's capacity plus one host seat exceeds the account's limit, and
`GET /meetings/providers/{provider}/capabilities` returns the limit. **Only Zoom reports one**; Google Meet and Teams are `unverified` and never blocked.
Webinar creation is not built (`creation_available: false`).

Proposed for webinars: `meeting_type: "meeting" | "webinar"` on the meeting settings routes of events, sessions and trainings; 422 `WEBINAR_NOT_AVAILABLE` when the
account has no webinar licence. Zoom first. Whether IHP must register each attendee with the webinar is to be decided.

### 4.4 Capacity against expected registrations (200, 500, 1000+)
Today the comparison uses the listing's **capacity**, not registrations, and a listing without a capacity is never blocked. Sizes above a few hundred depend on
the business's licence; IHP cannot raise a provider's limit.

Proposed: `GET /meetings/capacity-check?resource_type=&resource_id=&expected=500`

```json
{ "capacity": 500, "registered": 212, "expected": 500, "required_seats": 501,
  "options": [ { "provider": "zoom", "meeting_type": "meeting", "provider_limit": 100, "status": "insufficient" },
               { "provider": "zoom", "meeting_type": "webinar", "provider_limit": 500, "status": "insufficient" },
               { "provider": "google_meet", "meeting_type": "meeting", "provider_limit": null, "status": "unverified" } ] }
```

plus one notification when confirmed registrations pass the provider's limit. For Meet and Teams the business could state its plan limit, shown as a
warning only (to decide: today nothing typed in by a person counts).

## 5. Enterprise configurable forms

Full API: [enterprise-forms.md](enterprise-forms.md).

### 5.1 Default field visibility (changed)
A form created **without `sections`** now has all 22 standard fields switched on. Only business name, legal name and business email are required; "required" is set
separately. So switch off what a form should not ask (logo and banner now show by default).
Unchanged: existing forms, the built-in default form and the basic form (four fields). If the frontend sends `sections` when creating, what it sends is used, and
standard fields it leaves out are stored switched off.

### 5.2 Field configuration
Every field: `id`, `key` (`^[a-z][a-z0-9_]{1,39}$`, fixed), `label` (120), `type` (fixed), `renderer` (follows the type), `placeholder` (120), `help_text` (300),
`required`, `enabled`, `order`, `validation`, `options`, `visibility` (`published` \| `enterprise_admin_only`), `system` (protected). Conditional visibility as on
[Training](training-form-frontend-settings.md). On standard fields only label, placeholder, help text, required and enabled can change; the three mandatory ones are locked.

The same list is served by `GET /enterprises/form-configuration/admin/{id}/common/field-types`.

| Type | Renderer | Validation rules | Value |
|---|---|---|---|
| `short_text` | `text_input` | `min_length`, `max_length` (up to 500, default 255), `pattern`, `format`: `email`/`phone` | string |
| `long_text` | `textarea` | `min_length`, `max_length` (up to 10000, default 5000) | string |
| `rich_text` | `rich_text_editor` | `min_length`, `max_length` (up to 100000), counted without tags | HTML, sanitised |
| `dropdown` | `select` | none; 1 to 50 options | option value |
| `radio` | `radio_group` | none; 2 to 50 options | option value |
| `checkbox` | `checkbox_group` | `min_items`, `max_items`; 1 to 50 options | list of option values |
| `number` | `number_input` | `min`, `max`, `decimals` (0 to 6) | number |
| `date` | `date_picker` | `min`, `max`, `not_in_past`, `not_in_future` | `YYYY-MM-DD` |
| `time` | `time_picker` | `min`, `max` | `HH:MM` |
| `datetime` | `datetime_picker` | `min`, `max`, `not_in_past`, `not_in_future` | ISO 8601 |
| `toggle` | `switch` | none | `true`/`false` |
| `reference_url` | `url_input` | `require_https`, `allowed_providers`: `youtube`/`vimeo`/`external`, `max_items` (1 to 20) | `{url, label?}`; a list when `max_items` is set |
| `tags` | `tag_input` | `max_items` (up to 20, default 10), `max_length` (up to 50, default 30) | list of strings |
| `additional_images` | `image_uploader` | `min_items`, `max_items` (default 10), `max_file_size_mb` (up to 20), `allowed_types`: jpg, jpeg, png, webp, gif | list of files |
| `supporting_document` | `document_uploader` | `min_items`, `max_items` (default 10), `max_file_size_mb` (up to 50), `allowed_types`: pdf, doc, docx, xls, xlsx, ppt, pptx, txt, csv | list of files |
| `video` | `video_input` | `min_items`, `max_items` (default 3, up to 10), `max_file_size_mb` (up to 500), `allowed_types`: mp4, webm, mov, `allowed_providers`, `allow_upload` | list of videos |

**Upload restrictions.** Files go to `POST /uploads/` first. That route is stricter than the field rules:

* At most **100 MB**, so a video above that cannot be uploaded (use a link).
* It refuses `xls`, `ppt`, `txt` and `csv`, although a document field lists them.
* Its download links need **no sign-in**. Do not collect identity or licence documents this way.
* Field type and size rules check what the request declares, not the file's content.
* It answers `{url, name, size, type}`. Send the value as `{url, name, size, content_type}` (rename `type`). Keep the relative `url` as returned.

**Fixed:** saving a whole form (`PUT .../admin/{id}` with `sections`) silently removed rules such as `decimals`, `format`, `allowed_types` and `not_in_past`.
The same applied to Event, Training and Program forms. Rules lost before this release must be set again.

### 5.3 Dynamic option sources
Only **Base currency** has one. In `GET /enterprises/me/setup-form` and `GET /enterprises/{id}/form-details` its `options` arrive filled:
`[{"value": "INR", "label": "INR - ..."}]` (enabled currencies; also public at `GET /currencies`). In the builder view it has `options_source: "currencies"` and no options.
Custom dropdowns have fixed options only. Category is free text.

### 5.4 Date and time
| Type | Send | Stored and returned | Timezone |
|---|---|---|---|
| `date` | `2026-01-31` | the same | none |
| `time` | `09:30` (seconds accepted) | `09:30` | none |
| `datetime` | ISO 8601, **with `Z` or an offset** | UTC without suffix, e.g. `2026-01-31T04:00:00` | Read it as UTC. A value sent without an offset is taken as UTC |

`not_in_past` / `not_in_future` use the server's date (UTC in deployment).

### 5.5 Video values
Both links and uploaded files. One item or a list; each a URL string or `{url, name?, size?, content_type?, alt?, caption?, file_id?}`. Always returned as a list with
`provider`: `youtube`, `vimeo`, `external` or `upload`, plus `video_id` and `thumbnail_url` where known.

### 5.6 Super Admin media uploads
`POST /uploads/` (multipart `file`, `folder=enterprise`; no `field_key`) with the Super Admin's token, then
`PATCH /enterprises/{id}/form-details` `{"values": {"logo_url": [{"url": "…", "name": "logo.png", "size": 900, "content_type": "image/png"}]}}`.

### 5.7 Assigning a form to an approved tenant
**Yes**, any time before setup is completed: `PUT /enterprises/form-assignments/{tenantId}` `{"configuration_id": "…"}`. The form must be active and published.
It applies even when `ENTERPRISE_FORM_REQUIRED_FROM` is not set.
409 `ENTERPRISE_ALREADY_EXISTS` if an Enterprise already carries that tenant id.
An older Enterprise **not yet linked** to the tenant is not detected: a Super Admin should link it first (`PUT /enterprises/{id}` `{"tenant_id": "…"}`), or setup
creates a second one.

### 5.8 Existing Enterprises and tenants without a form
* Completed Enterprises do not repeat onboarding and lose nothing. `form-details` shows the standard fields; an edit changes only the fields sent.
* A tenant without an assignment and without an Enterprise gets the **basic** four-field form, not the active default form, until `ENTERPRISE_FORM_REQUIRED_FROM`.
* From that date, new tenants wait for an assignment. Older ones are exempt only if Auth returns `createdAt` (not confirmed); otherwise register them with
  `POST /enterprises/form-assignments/basic`.

### 5.9 Versions
An assignment keeps **the version published when it was made**. Publishing a new one moves nobody. Before setup is completed, assign the same form with
`"use_latest_version": true` to move it. Completed Enterprises keep their version for good.

### 5.10 Batch saving
**Available, no new endpoint needed:** `PUT /enterprises/form-configuration/admin/{id}` `{"sections": [...]}` saves all ordering, moving, enabling and labels in one request.

* Order comes from each section's and field's **`position`**, not from the array order.
* Send the whole tree from `draft_version` (or `published_version`), and `If-Match: <etag>` to get 409 `VERSION_CONFLICT` instead of overwriting.
* On a published form it starts a new draft; publish afterwards.

The one-step routes (`.../common/sections/order`, `.../common/sections/{id}/fields/order`) remain.
