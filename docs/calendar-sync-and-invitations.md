# Scheduling, final release: service meetings, unified calendar, calendar sync and customer invitations

Status: implemented on branch `shree`, uncommitted. **Tested with fake Zoom / Google / Microsoft / SMTP sessions on SQLite only.** Nothing has
been run against real Google, Microsoft or Zoom accounts, a real mail server, PostgreSQL or staging.
Deploy: `alembic upgrade heads` (new migration `b8d1e4f7a0c3`, after `a7c0d3e6f9b2`: four new tables, nothing existing changes).
Machine-readable contract: `docs/scheduling-final-release.openapi.json` (14 paths, 22 schemas, extracted from the app's OpenAPI).

---

## 1. Automatic virtual meetings for Service bookings

Reuses the Meetings infrastructure of Events and Trainings: the same providers (Zoom, Google Meet, Teams), the business's OAuth connection
(`/api/v1/meetings/providers/...`), encrypted tokens, retries and `meeting_link_failed` alerts.

**Behaviour:**
- **When a meeting is created:** a confirmed online appointment gets its own meeting when automatic links are on. "Confirmed" means a free
  booking, a verified payment, a manual booking, or an admin confirming.
- **Group Services** (`max_participants > 1`): one shared meeting per slot. Cancelling one participant keeps it for the others; it is
  deleted when the last one leaves.
- **Reschedule:** a 1:1 meeting is moved at the provider (same link). A group booking joins the new slot's meeting.
- **Cancel:** the booking's own meeting is deleted at the provider.
- **Manual fallback, unchanged:** the Service's pasted `meeting_url`, `meeting_passcode` and `meeting_instructions` are used whenever there is
  no generated meeting (automatic off, no provider connected, or generation failed). Editing the Service still edits them.
- **Failures:** never affect the booking. The appointment is `failed` with `last_error`; the Enterprise Admin is alerted
  (`meeting_link_failed`); the background retry tries up to `MEETING_GENERATION_MAX_ATTEMPTS`; the pasted link is used meanwhile.
- **Customers:** they still see the link only in the joining window, in the booking detail (`meeting`, now with `link_source`). It is never
  in a push.

| Endpoint | Who | Purpose |
|---|---|---|
| `GET /api/v1/service-bookings/{booking_id}/meeting` | Enterprise Admin, the assigned Provider, Super Admin (read). Customer → 403 | Actual `meeting_link`, `provider`, `passcode`, `dial_in`, `status` (`created` \| `failed` \| `manual` \| `none` \| `not_applicable`), `link_source`, `last_error`, `attempts`, `needs_attention`, `manual_fallback`, `shared_with_slot`, `connection_status` |
| `POST /api/v1/service-bookings/{booking_id}/meeting/generate` | Enterprise Admin (Provider / Super Admin → 403) | Create now / Retry. 409 with a reason when no provider is chosen, connected or enabled. 422 for in-person |
| `GET /api/v1/meetings/services/{service_id}` | Enterprise Admin; Provider (own service) and Super Admin read | `provider`, `auto_generate`, `connection_status`, `manual_link` / `manual_passcode` / `manual_instructions`, `shared_per_slot`, `failed_upcoming` |
| `PUT /api/v1/meetings/services/{service_id}` | Enterprise Admin | Set `provider` (`zoom` \| `google_meet` \| `teams` \| null = business default), `auto_generate`, `manual_link`, `manual_passcode`, `manual_instructions`. Changing the pasted details notifies upcoming online appointments (`service_booking_meeting_updated`) |

Staff now also get `status`, `last_error`, `attempts`, `dial_in` and `needs_attention` inside the booking detail's `meeting` block.

---

## 2. Unified calendar: `GET /api/v1/calendar`

**Query parameters:**
- `date_from`, `date_to` (local days, inclusive, at most 62) and `timezone` (IANA, default Asia/Kolkata).
- `modules=service,event,training`.
- Filters: `enterprise_id`, `tenant_id` (Super Admin), `provider_id`, `service_id`, `event_id`, `training_id`, `include_cancelled`.

**Who sees what is decided by role:**

| Role | Sees |
|---|---|
| Enterprise Admin | Everything of their business (`scope: business`) |
| Provider | Only their own appointments (`provider_user_id`) and live sessions of trainings they instruct (`instructor_id`) (`scope: assigned`). **No Events: an Event has no assigned-Provider field** (decision needed below) |
| Super Admin | Every business, read only (`scope: platform`) |
| Customer | 403 (use My Bookings) |

**Entries (`kind`):**
- `service_appointment`: one per 1:1 booking, with the customer and reference.
- `service_group_slot`: one per slot of a group Service.
- `event`: an Event without sessions.
- `event_session`: one per session.
- `training_session`: one per live session. Self-paced Trainings have none.

**Fields of each entry:**
- **Attendees:** `attendees {registered, capacity, pending_payment, available}`, so there is no line per participant.
- **Display:** `status`, `color_key` (with `legend` in the response), `meeting {online, link_ready, link_source}` (the link itself is never
  in the feed), and `detail_path`.

**Errors:** 422 `RANGE_TOO_LONG`, `TOO_MANY_ENTRIES` (over 3000), `INVALID_TIMEZONE`, `INVALID_MODULES`.

The existing Service-only feeds (`/service-bookings/assigned/calendar`, `/enterprises/{id}/service-bookings/calendar`) are unchanged.

---

## 3. Google Calendar / Microsoft Outlook sync (merchant)

**One way:** confirmed appointments and scheduled sessions go into the business's calendar. Changes made in that calendar never change a
booking.

**What is synced:**
- 1:1 appointments.
- Group slots, as one entry with the booked count.
- Event sessions, or the whole Event when it has no sessions. A session is *scheduled* when it has a `session_date` and a 24-hour `start_time`; unscheduled
  sessions get no entry. When **none** is scheduled, the whole Event is written instead (it must be published, with a start date and an end date, if any,
  after it). Scheduling a session later replaces that entry with the session entries. This fallback is for the business's calendar only: customers are not
  invited from it.
- Training sessions: standalone live sessions and the curriculum's scheduled Live and Venue lessons (`resource_type: "training_lesson"`). A Venue lesson
  needs a date and time; its location is the lesson's `venue` and `address`, else the Training's. It has no meeting.
- Not the Training's whole period: only dated sessions and lessons (the `.ics` file and the platform calendar do show the period).
- Never: pending-payment bookings or self-paced Trainings.

**Meeting link:** the business's entry has the link (and passcode) in the description, and as the location when there is no venue. An event session without its
own meeting shows the event's. Creating, changing or removing a meeting rewrites the entry.

**Google Meet and Google Calendar in one place:** a Meet meeting is itself a Google Calendar event in the primary calendar of the account that was connected
for meetings. When calendar sync writes to that **same account's primary calendar**, it uses that event as its entry (one entry, not two). With another account
or another calendar, both exist. A meeting for a whole event that also has sessions stays as its own entry spanning the event. A resync removes duplicates
written earlier for upcoming entries.

**Lifecycle:**
- Created on confirm, updated on reschedule, schedule or venue change, removed on cancellation.
- Repeating is safe: there are no duplicates (Google uses our own event id; Outlook uses `transactionId`).

| Endpoint | Who | Purpose |
|---|---|---|
| `GET /api/v1/calendar-sync/status` | Enterprise Admin; Super Admin with `tenant_id` | Connection, chosen calendar, `customer_invitations`, provider availability, counts of `synced` / `failed` / `missing_externally` |
| `POST /api/v1/calendar-sync/connect/{google\|microsoft}` | Enterprise Admin | `authorization_url` (OAuth). Callback redirects to `{FRONTEND_URL}/settings/calendar?calendar_provider=…&calendar_connected=true\|false[&reason=…]`. `reason=missing_permissions`: not every Google permission was ticked; nothing is saved. One account per business (409 `ALREADY_CONNECTED`); 409 `PROVIDER_NOT_SET_UP` until credentials exist |
| `GET /api/v1/calendar-sync/calendars` | Enterprise Admin | Writable calendars of the connected account (`selected` flag). 409 `RECONNECT_NEEDED` |
| `PUT /api/v1/calendar-sync/settings` | Enterprise Admin | `calendar_id` (null = primary), `customer_invitations` |
| `POST /api/v1/calendar-sync/resync?days=60` | Enterprise Admin | Write every upcoming appointment and session (after connecting or reconnecting) |
| `GET /api/v1/calendar-sync/items?status=` | Enterprise Admin; Super Admin | The integration log: external id, status, attempts, last error |
| `POST /api/v1/calendar-sync/items/{id}/retry` | Enterprise Admin | Sync again; also recreates an entry deleted externally |
| `DELETE /api/v1/calendar-sync/connection` | Enterprise Admin | Disconnect. Bookings untouched; external events left in place |
| `GET /api/v1/calendar-sync/admin/overview` | Super Admin | Connections, reconnects needed, failures per business |

**Failure handling:**
- **Failed write:** the item becomes `failed`, is retried by the scheduled `calendar` finance job (`CALENDAR_SYNC_MAX_ATTEMPTS`, default 5),
  and the Enterprise Admins get **`calendar_sync_failed`**: "Calendar synchronization failed for {ref}. The booking remains confirmed. Please
  review the integration."
- **Expired or revoked authorization:** the connection becomes `reconnect_needed` and admins get **`calendar_reconnect_needed`** ("Reconnect
  your calendar…"). Bookings continue; sync pauses.
- **Event deleted in the external calendar:** the item becomes `missing_externally` and admins get **`calendar_event_missing`**, once. It is never
  recreated silently; use retry or Resync. The entry is still looked for on later changes, and the flag clears if the event is there.
- **Another calendar chosen:** an entry moves there on its next change or on Resync (removed from the old one), so it is not left behind as a copy.
  Reconnecting an account selects the calendar chosen before.

## 4. Customer calendar invitations (email)

An email with an iCalendar invitation goes over the platform SMTP settings. It contains a `text/calendar; method=REQUEST|CANCEL` part, which
Gmail and Outlook show as an invitation, plus an `invite.ics` attachment.

**When invitations are sent:**
- **REQUEST:** when a booking, registration or enrolment is confirmed, or when its date, time, title or venue changes. The UID stays the same
  and SEQUENCE increases, so the customer's calendar updates the same entry. A Service booking uses the same UID as its
  `/service-bookings/{id}/calendar.ics`.
- **CANCEL:** when it, or the whole Event or Training, is cancelled.
- **Nothing:** for a pending payment, past entries, self-paced Trainings, or when the business switched invitations off.
- **Scope:** works with or without a connected merchant calendar.

**Content and replies:**
- No meeting link in the invitation; customers sign in to the app with the invited e-mail address and open it there.
- The time in the e-mail text is in the booking's, event's or training's time zone; the attached file stays in UTC.
- `RSVP=FALSE`; a customer's Accept or Decline never changes the booking.

**Settings, log and retries:**
- **Per business:** `PUT /calendar-sync/settings {"customer_invitations": true|false}`. The platform default is
  `CALENDAR_INVITES_DEFAULT=true`.
- **Log:** `GET /api/v1/calendar-sync/invites?status=failed`.
- **Retries:** failed sends are retried by the `calendar` finance job (`CALENDAR_INVITE_MAX_ATTEMPTS`).

---

## Credentials and configuration still needed (nothing here is a key in chat)

### A. Google: Calendar sync, plus Google Meet (already used by Meetings)
1. **Google Cloud project:**
   - Enable the **Google Calendar API**.
   - OAuth consent screen: External; app name, support email, privacy-policy and terms URLs, authorised domain.
   - Add scopes `https://www.googleapis.com/auth/calendar.events`, `https://www.googleapis.com/auth/calendar.calendarlist.readonly`,
     `https://www.googleapis.com/auth/userinfo.email`.
   - **These are sensitive scopes.** Google must verify the app before more than about 100 outside accounts can connect. Allow time for this.
2. **OAuth client** (type Web application). Authorised redirect URIs:
   - `https://<api-host>/api/v1/calendar-sync/oauth/callback/google`
   - (Meet, already) `https://<api-host>/api/v1/meetings/oauth/callback/google_meet`
3. **Server `.env`:**
   - `GOOGLE_CALENDAR_CLIENT_ID`, `GOOGLE_CALENDAR_CLIENT_SECRET`.
   - Or leave them empty to reuse `GOOGLE_MEET_CLIENT_ID` / `_SECRET`; that client then needs both redirect URIs and the extra scopes.

### B. Microsoft: Outlook / Microsoft 365 calendar sync, plus Teams (already used by Meetings)
1. **Microsoft Entra ID (Azure AD) app registration:**
   - Supported account types: any organisational directory + personal accounts if consumers' Outlook.com should work. That corresponds to
     tenant `common`.
   - **Delegated** Microsoft Graph permissions: `offline_access`, `User.Read`, `Calendars.ReadWrite` (Teams already needs
     `OnlineMeetings.ReadWrite`).
   - Some organisations require **admin consent** for `Calendars.ReadWrite`.
2. **Redirect URIs (Web):**
   - `https://<api-host>/api/v1/calendar-sync/oauth/callback/microsoft`
   - (Teams, already) `https://<api-host>/api/v1/meetings/oauth/callback/teams`
   - Create a **client secret** (note its expiry date).
3. **Server `.env`:**
   - `MICROSOFT_CALENDAR_CLIENT_ID`, `MICROSOFT_CALENDAR_CLIENT_SECRET`, `MICROSOFT_CALENDAR_TENANT` (default `common`).
   - Or leave them empty to reuse `MICROSOFT_CLIENT_ID` / `_SECRET` / `MICROSOFT_TENANT`; add the calendar permission and redirect URI to that
     app.

### C. Zoom (Meetings; needed for Zoom links on Service bookings)
- **App:** a Zoom Marketplace **General app** (user-managed OAuth). Its scopes must allow reading the user (`GET /users/me`) and creating,
  updating and deleting their meetings (`POST /users/me/meetings`, `PATCH` / `DELETE /meetings/{id}`). In Zoom's granular scopes that is
  likely `user:read:user`, `meeting:write:meeting`, `meeting:update:meeting`, `meeting:delete:meeting`; confirm the exact names on the
  app's Scopes page.
- **Redirect:** `https://<api-host>/api/v1/meetings/oauth/callback/zoom`.
- **Server `.env`:** `ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET`.

### D. Common to all OAuth integrations
- **`MEETING_TOKEN_ENCRYPTION_KEY`:** long random text that encrypts all stored tokens (meetings and calendars). Set it once and keep it;
  changing it forces every business to reconnect.
- **`CALENDAR_OAUTH_REDIRECT_BASE` / `MEETING_OAUTH_REDIRECT_BASE`:** the public `https://<api-host>`, or set `PUBLIC_API_BASE_URL`.
- **`FRONTEND_URL`:** where admins land after OAuth. The frontend needs `/settings/calendar` and `/settings/meetings` pages that read the
  query parameters.

### E. Email (customer invitations)
- **Today:** `SMTP_HOST`, `SMTP_PORT`, `email_user`, `email_pass` (default smtp.gmail.com:587 with STARTTLS).
- **For production volumes:** use a transactional provider's SMTP (Amazon SES, SendGrid, Postmark, Mailgun) instead of a Gmail mailbox.
- **`CALENDAR_INVITE_FROM`:** a sender on your own domain (e.g. `bookings@<your-domain>`), with **SPF, DKIM and DMARC** records for that
  domain, or invitations will land in spam or be rejected.
- **Optional:** `CALENDAR_INVITES_DEFAULT` (default true).

---

## Decisions needed
1. **Provider calendar and Events.** Events have no assigned-Provider field, so Providers see no Events in `/calendar`. Should Events get
   one (e.g. a host Provider), or should Providers see all Events of their business?
2. **Invitation default.** Invitations are ON by default for every business (`CALENDAR_INVITES_DEFAULT=true`). Confirm, or default to off
   until each business opts in.
3. **Content of the business's calendar entries.** Entries include the customer name and booking reference (the merchant's own calendar).
   Confirm this is acceptable, since external calendars may be shared inside the business.

## Update 2026-12-16: republishing, reconnecting and the OAuth return address

* **Republish.** Google keeps a deleted event as `cancelled` under the same id. Removing and republishing now restores it (`status: confirmed`). An event the
  merchant deleted in Google is still reported as `missing_externally` (before this fix it was silently counted as `synced`).
* **Entries already stuck** (item `synced`, event missing): `POST /calendar-sync/items/{id}/retry`, or unpublish and publish once.
* **Reconnect.** After disconnect + connect (same or another account), `POST /calendar-sync/resync` writes the upcoming entries again without duplicates.
* **Return address.** The callback goes to `FRONTEND_URL` + `CALENDAR_OAUTH_RETURN_PATH` (default `/admin/settings?tab=calendar`), with `calendar_provider`,
  `calendar_connected` and, on failure, `reason`. To return to another frontend (for example localhost against the staging API), list its exact origin in
  `OAUTH_RETURN_ORIGINS`; `POST /calendar-sync/connect/{provider}` then uses the request's `Origin` header, or an explicit `?return_origin=`. Anything not
  listed goes to `FRONTEND_URL` (an explicit unlisted `return_origin` is refused with 422). Meeting providers work the same way with `MEETING_OAUTH_RETURN_PATH`.
  Provider-console redirect URIs do not change: they point at the API.

## Switching from Google to Outlook, or back (2026-12-22)

Event ids belong to the provider that issued them. After a switch, the id of the previous provider is never sent to the new one: the entry is
created in the newly connected calendar and the new id replaces the old. Events already written to the previous calendar are left there, and nothing
else in either calendar is touched.

Rows left `failed` with "The Id is invalid." by the earlier behaviour need no database change: after deploying, run `POST /calendar-sync/resync`
(upcoming entries) or `POST /calendar-sync/items/{id}/retry` (one entry). A cancelled booking among them closes as `removed`.

## Manual resync
`POST /calendar-sync/resync` writes every entry of the next `days` again (nothing already over), even one that reads `synced`, and puts back any that is missing from the external
calendar, **including one deleted there by hand**. Automatic sync still only flags a hand-deleted entry (`missing_externally`).
A shared slot whose only booking moves to another time has its old entry removed.

## .ics downloads
Online entries have `LOCATION: Online` (when there is no venue) and a joining instruction. The meeting link and passcode are included only when the caller is
signed-in staff of the business that owns the listing; a downloaded file can be forwarded, so nobody else gets them. An Event file holds the whole event and each
session; a Training file holds the whole training and each live session, Live lesson and Venue lesson.
