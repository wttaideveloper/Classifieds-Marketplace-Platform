# Custom calendar and meeting integrations: answers and proposed API

Prepared 2026-12-28 from the current code and vendor documentation, then updated with the decisions received the same day. **Apple Calendar and generic
CalDAV are now built: [custom-calendar-integrations.md](custom-calendar-integrations.md) is the contract for them and replaces sections 10 and 4 here for
calendars.** Everything else is still a proposal. Background: [custom-integrations-feasibility.md](custom-integrations-feasibility.md).

## Decisions received

| # | Question | Decision |
|---|---|---|
| D1 | Custom calendar replaces Google / Outlook? | One active calendar per enterprise; it can be switched to a custom one |
| D2 | Super Admin approval per type? | No. Types are available by default; Super Admin can switch one off for the platform |
| D3 | Platforms | Apple Calendar and generic CalDAV first; investigate Calendly separately; consider Webex |
| D4 | Whereby | Deferred until a client needs it |

## Calendly investigation

- **It cannot be a calendar we write to.** Its API books an invitee into one of the merchant's existing event types; it cannot create a free entry for our
  appointment, session or lesson.
- **Google and Outlook users are already covered.** Calendly can check Google, Office 365 / Outlook.com and Exchange calendars for conflicts, so bookings we
  write there block Calendly slots, provided the merchant has connected that calendar to Calendly.
- **Apple users are not.** Calendly's current list of connectable calendars does not include iCloud, and search results say it stopped accepting new iCloud
  connections in August 2024 (that page could not be opened to confirm).
- **A possible later feature: import Calendly bookings** (its booking and cancellation webhooks) so they show in the platform calendar and block our slots.
  This is inbound sync, which no provider has today, and needs its own design. Calendly's community says webhooks are available on the free plan.
- **Not recommended:** sending customers to a Calendly page for a Service. It would bypass our booking and payment.

Recommendation: build nothing for Calendly unless a client wants its bookings imported.

## 0. Initial provider list

| Provider | Kind | Type key | Sign-in | Release | Note |
|---|---|---|---|---|---|
| Apple iCloud Calendar | calendar | `caldav` (preset `icloud`) | Apple Account e-mail + app-specific password | 1 | |
| Zoho Calendar | calendar | `caldav` (preset `zoho`) | Zoho account + app-specific password with 2FA | 1, after a server test | Server address depends on the Zoho data center |
| Nextcloud | calendar | `caldav` (preset `nextcloud`) | user + app password, own server URL | 1 | Server must be reachable on public HTTPS |
| Other CalDAV server | calendar | `caldav` (preset `other`) | user + password, own URL | 1 | Best effort: each server is tested by the connection test |
| Cisco Webex | meeting | `webex` | OAuth | 2 | |
| Whereby | meeting | `whereby` | API key | deferred (D4) | No update operation |
| Your own platform | meeting | `meeting_connector` | API token | 3 | The enterprise builds the connector |
| Calendly | | | | **not included** | See below |

## 1. Calendar providers

- **CalDAV** covers iCloud, Zoho, Nextcloud and other compatible servers with one adapter. It does not cover Microsoft 365 / Exchange (use the Outlook integration).
- **Own server URL and credentials:** yes, within the rules in section 4. A server on a private network cannot be reached.
- **Calendly:** it is a booking tool, not a calendar we can write to. Its API books an invitee into one of the merchant's existing event types; it cannot create a free entry for our appointment, session or lesson. A separate "Calendly adapter" would not do what calendar sync does. A merchant using Calendly normally has it check their Google or Outlook calendar for conflicts, so bookings we write there block Calendly slots.
- **Operations (CalDAV):** choose calendar, create, update, cancel, resync, retry: yes.
- **Direction:** outbound only, as today. External changes and availability are not imported. The only thing noticed is an entry deleted externally, and only when we next write it (`missing_externally`). Importing busy times would be a separate feature.

## 2. Meeting providers

- **Webex and Whereby:** possible. Once the adapter is deployed, the Enterprise Admin connects them alone (Webex by OAuth, Whereby by API key).
- **Webex:** needs a meeting host licence on the authorizing user. The platform registers one Webex integration, as for Zoom.
- **Whereby:** the API has create, get, list and delete only. A reschedule means a new room and a **new link**, and participants are notified. The API key comes from Whereby Embedded, not from an ordinary room subscription.
- **Unsupported platforms:** manual meeting links stay available for events, event sessions and service appointments, and training keeps "other".
- **Custom connector:** yes, the enterprise (or its integrator) needs a developer to host these endpoints over HTTPS:

| Call | Body | Reply |
|---|---|---|
| `GET {base_url}/health` | | `{"name": "...", "capabilities": {"update": true, "delete": true}}` |
| `POST {base_url}/meetings` | `{request_id, title, description, start_utc, end_utc}` | `201 {external_id, join_url, passcode?}` |
| `PATCH {base_url}/meetings/{external_id}` | same fields | `2xx` |
| `DELETE {base_url}/meetings/{external_id}` | | `2xx` or `404` |

`Authorization: Bearer <token>`. The same `request_id` must not create a second meeting. `401` = reconnect needed; `429` / `5xx` / timeout = retry later; other `4xx` = rejected.
`create` is required. Without `update`, a reschedule deletes and recreates. Without `delete`, cancellation removes the link on our side only.

- **Automatic generation, updates, cancellation, retry** across events, event sessions, training lessons and service bookings (dedicated and shared-slot): yes, all go through one meeting service.
- **Limitations in metadata:** yes, `capabilities` in section 8.

## 3. Configuration and ownership

- **Who adds:** the Enterprise Admin, for the types a Super Admin has switched on (D2).
- **Multiple accounts:** several saved calendar integrations, one connected at a time. Several meeting connectors. One account each for Zoom, Google Meet, Teams, Webex and Whereby (as today).
- **Scope:** enterprise-wide. Connections per staff member or per individual staff provider are not supported.
- **Individual providers:** an approved individual provider with portal access owns their own business and uses the same routes. Portal access creation is switched off by default (`PROVIDER_PORTAL_PROVISIONING_ENABLED`).
- **Dynamic fields:** yes, returned by the catalog (section 10).
- **IDs:** each custom integration gets an `integration_id` (UUID) that never changes on rename, credential change or reconnect. The `provider` value used on meetings and sync items is `caldav`, `webex`, `whereby`, or for a connector `cx_` + 16 characters, also permanent. Deleting archives the record so history keeps its name.

## 4. Authentication and security

| Type | Fields | Token handling |
|---|---|---|
| `caldav` | preset, server URL (preset fills it), username, password | stored encrypted; no refresh |
| `webex` | none (OAuth) | backend builds the authorization URL, handles the callback and refreshes, as for Zoom |
| `whereby` | API key | stored encrypted |
| `meeting_connector` | name, base URL, API token | stored encrypted |

- Secrets are write-only: never returned or logged. Responses show `"secret_set": true`.
- Replacing credentials keeps the same integration, so existing meetings and entries stay linked.
- Invalid, expired or revoked credentials: status `reconnect_needed` and a notification to the admin, as today.
- **Custom URLs:** `https` only; private, loopback, link-local and cloud-metadata addresses refused after DNS resolution; the checked address is the one connected to; each redirect is checked again and credentials are never sent to another domain; timeouts and response size limit.
- **Permissions:** Enterprise Admin manages their own business only (from the token, never from the request). Super Admin: reads and the platform switch. Staff and customers: no access. Another business's integration answers 404.
- Before storing enterprise passwords, set a dedicated `MEETING_TOKEN_ENCRYPTION_KEY`. Without it the key is derived from `SECRET_KEY`. Changing it later forces existing connections to reconnect.

## 5. Connection lifecycle

Create, test, connect, reconnect, update, disconnect, delete, account details, enable / disable and default provider are all supported in the proposal.
Disable and test do not exist today.

### What happens to existing links and calendar entries

| Action | Existing links | Synced calendar entries | Later reschedule / cancel | New operations |
|---|---|---|---|---|
| Disable (proposed) | stay | stay | still sent (credentials kept) | refused |
| Disconnect (today) | stay | stay | **not sent to the provider** | refused |
| Delete (proposed) | stay, name kept | stay | not sent | not offered |

Links keep working only as long as the meeting exists at the provider and the account stays active.

### Gaps in today's behaviour, to fix with this work (they affect the built-ins)

1. Disconnecting a meeting provider leaves it set as the default.
2. A reschedule or cancellation the provider rejects is only logged on the server: no status, retry or notice.
3. Meetings created before a disconnect are not updated or cancelled even after reconnecting.
4. A booking cancelled while the calendar is disconnected can remain in the external calendar after reconnecting and resyncing.
5. Calendar connect, disconnect and settings changes are not audited.
6. A meeting creation that times out is retried once, and we send Zoom and Teams no repeat-protection id, so an unused second meeting can appear in that account.

## 6. Events, Training and Services

| Question | Answer |
|---|---|
| Custom providers in meeting dropdowns | Yes, after the fixed lists are opened (backend: provider routes, training `meeting_provider`, event form options; frontend: build lists from `GET /meetings/providers`) |
| Default provider and automatic generation | Yes |
| Dedicated and shared-slot meetings | Both |
| Customer invitations and link access restrictions | Unchanged |
| Changes and cancellation go to the original integration | Yes while it is connected. After disconnect or delete, no |
| Historical meetings with a removed provider | Link and provider name still shown |

A custom provider must be excluded from the older event code that invents a placeholder link for providers it does not know.

## 7. Calendar sync and monitoring

- Sync, resync, retry, history: reused. Rules for event sessions, training lessons and service bookings: unchanged.
- Customer invitations (`.ics` e-mail) and downloads do not depend on the merchant's calendar: unaffected.
- **Duplicates:** one record per appointment or session. Google uses a fixed event id and Outlook a transaction id; CalDAV will use a fixed UID. Reconnecting to a *different* account creates the entry there; the old one stays in the old calendar.
- **Monitoring:** custom calendars appear in `GET /calendar-sync/admin/overview`; meeting actions in `GET /meetings/audit`. There is no platform-wide view of failed meetings today (proposed: add it).
- **Errors:** today there is `status`, `attempts` and a text `last_error`. Proposed additions: `error_code`, `retryable`.

## 8. Capability metadata (proposed)

```json
{
  "auth_methods": ["api_key"],
  "calendar": null,
  "meeting": { "create": true, "update": false, "delete": true, "passcode": false, "reschedule_changes_link": true,
               "resource_types": ["event", "event_session", "training_session", "training_lesson", "service_booking", "service_slot"] },
  "reconnect": true, "retry": true, "resync": false,
  "account_requirements": "Whereby Embedded account",
  "participant_limit": null,
  "webinar": false,
  "transcripts": false
}
```

`null` / `false` means we do not offer or cannot read it. None of the current integrations reads participant limits. Webinars and transcripts fit this structure as new flags, but **will need extra permissions, so merchants will have to reconnect when those are added**.

## 9. Backward compatibility

| Statement | Answer |
|---|---|
| Built-in providers unchanged | Yes, apart from the gap fixes if you approve them |
| Existing OAuth connections need no reconnection | Yes, as long as the encryption key is not changed |
| Existing identifiers and meeting settings valid | Yes; only new nullable columns and a new table |
| Links, synced items and invitations preserved | Yes |
| Existing API consumers, including mobile | **Needs one check.** `provider` is a closed list (`zoom`, `google_meet`, `teams`; `google`, `microsoft`). A new value can break a strictly typed client |

Proposed to protect old clients: in **customer** responses `provider` stays a built-in value or `null`, `provider_label` carries the name, and a new `provider_key` carries the custom value. Provider lists include new entries only with `?include_custom=true`. **Mobile team: please confirm your app accepts `provider: null` with a label.** Admin web must treat `provider` as free text.

## 10. API contracts (proposed)

Base `/api/v1`. Enterprise Admin unless stated.

| Method and path | Purpose |
|---|---|
| `GET /integrations/provider-types` | catalog, capabilities, field definitions (only types switched on) |
| `GET /integrations/custom` / `GET .../{id}` | saved integrations |
| `POST /integrations/custom` | create |
| `PATCH /integrations/custom/{id}` | rename, settings, credentials, `enabled` |
| `POST /integrations/custom/{id}/test` | check without changing anything |
| `POST /integrations/custom/{id}/connect` | connect or reconnect with the saved credentials |
| `POST /integrations/custom/{id}/disconnect` | wipe credentials, keep the record |
| `DELETE /integrations/custom/{id}` | disconnect and archive |
| `PUT /integrations/admin/provider-types/{type}` | Super Admin: `{"enabled": true}` |

Webex uses the existing routes with `provider=webex`: `POST /meetings/providers/webex/connect`, `DELETE /meetings/providers/webex`; callback `/api/v1/meetings/oauth/callback/webex`.

Unchanged and reused: `GET /meetings/providers`, `GET|PUT /meetings/settings`, `PUT /meetings/events/{event_id}`, `POST /meetings/events/{event_id}/generate` (and the session, training and service routes), `GET /calendar-sync/status|calendars|items`, `PUT /calendar-sync/settings`, `POST /calendar-sync/resync`, `POST /calendar-sync/items/{item_id}/retry`, `GET /meetings/audit`.

### Catalog

`GET /integrations/provider-types`

```json
{ "items": [ {
  "type": "caldav", "kind": "calendar", "label": "CalDAV calendar", "connect": "credentials",
  "presets": [ { "key": "icloud", "label": "Apple iCloud", "values": { "server_url": "https://caldav.icloud.com" } } ],
  "fields": [
    { "key": "server_url", "label": "Server address", "input": "url", "required": true, "secret": false,
      "validation": { "max_length": 500, "pattern": "^https://" }, "help_text": "Your calendar server's CalDAV address" },
    { "key": "username", "label": "User name", "input": "text", "required": true, "secret": false, "validation": { "max_length": 255 } },
    { "key": "password", "label": "App password", "input": "password", "required": true, "secret": true, "help_text": "An app-specific password, not your normal one" }
  ],
  "capabilities": { "auth_methods": ["basic"], "calendar": { "list_calendars": true, "create": true, "update": true, "delete": true, "resync": true, "import_availability": false }, "meeting": null, "reconnect": true, "retry": true }
} ] }
```

`connect` is `credentials` or `oauth`. For `oauth` the entry also gives `connect_path`.

### Create

`POST /integrations/custom` → `201`

```json
{ "type": "caldav", "name": "Clinic iCloud", "preset": "icloud",
  "config": { "server_url": "https://caldav.icloud.com", "username": "clinic@example.com" },
  "secrets": { "password": "<app password>" } }
```

```json
{ "integration_id": "2c9a7f10-7d3e-4a35-9f3b-0a6b9f1e2d44", "type": "caldav", "kind": "calendar", "provider": "caldav", "name": "Clinic iCloud",
  "status": "not_connected", "enabled": true, "secret_set": true,
  "config": { "server_url": "https://caldav.icloud.com", "username": "clinic@example.com" },
  "account_email": null, "account_name": null, "connected_at": null, "last_tested_at": null, "last_error": null }
```

`name`: 1 to 80 characters, unique per business. Fields are validated by the catalog definitions. A connector is the same call with `type: "meeting_connector"`, `config.base_url`, `secrets.api_token`; its `provider` comes back as `cx_9f2a4b7c1d3e5f60`.

### Test

`POST /integrations/custom/{id}/test` → `200` either way

```json
{ "ok": false, "code": "AUTHENTICATION_FAILED", "message": "The server did not accept the user name and password", "retryable": false, "tested_at": "2026-12-28T10:15:00Z" }
```

Connect returns the integration with `status: "connected"`. A calendar connect while another calendar is connected: 409 `ALREADY_CONNECTED`.

### Provider list and default

`GET /meetings/providers?include_custom=true`

```json
{ "items": [
  { "provider": "zoom", "label": "Zoom", "custom": false, "platform_enabled": true, "configured": true, "can_connect": true, "status": "connected", "account_email": "host@example.com", "account_name": "Clinic", "connected_at": "2026-12-01T09:00:00", "is_default": false },
  { "provider": "cx_9f2a4b7c1d3e5f60", "label": "Our meeting tool", "custom": true, "integration_id": "7b1d…", "enabled": true, "platform_enabled": true, "configured": true, "can_connect": true, "status": "connected", "account_email": null, "account_name": null, "connected_at": "2026-12-28T10:20:00", "is_default": true }
], "default_provider": "cx_9f2a4b7c1d3e5f60", "auto_generate": true }
```

`PUT /meetings/settings` `{"default_provider": "cx_9f2a4b7c1d3e5f60"}`: only a connected, enabled provider; otherwise 409. Disconnect, disable and delete clear the default.

`GET /calendar-sync/status` keeps its fields; for a custom calendar `provider: "caldav"`, `provider_label: "Clinic iCloud"`, plus `integration_id`.

### Generation and sync

```
PUT  /meetings/events/{event_id}   {"provider": "cx_9f2a4b7c1d3e5f60", "auto_generate": true}
POST /meetings/events/{event_id}/generate
```

```json
{ "event_id": "…", "virtual": true, "provider": "cx_9f2a4b7c1d3e5f60", "provider_label": "Our meeting tool", "auto_generate": true,
  "connection_status": "connected", "status": "failed", "manual_link": null, "meeting_link": null, "link_source": "none",
  "passcode": null, "dial_in": null, "last_error": "The meeting provider did not answer in time", "error_code": "provider_timeout", "retryable": true,
  "attempts": 1, "needs_attention": true, "generated_at": null }
```

Sync items keep their shape and add `error_code`, `retryable`.

### Activity

`GET /integrations/custom/{id}/activity` → `{"items": [{"action": "connected", "actor_id": "…", "details": {}, "created_at": "…"}], "total": 1}`.
Actions: `created`, `updated`, `credentials_changed`, `tested`, `connected`, `disconnected`, `reconnect_needed`, `enabled`, `disabled`, `deleted`. Never a secret.

### Errors

New routes: `{"detail": {"code": "...", "message": "...", "errors": [{"field": "server_url", "message": "..."}]}}`. Existing meeting routes keep their text `detail`, so current clients do not break.

| Status | Code |
|---|---|
| 403 | `FORBIDDEN` |
| 404 | `INTEGRATION_NOT_FOUND`, `UNKNOWN_PROVIDER_TYPE`, `NOT_CONNECTED` |
| 409 | `PROVIDER_TYPE_DISABLED`, `ALREADY_CONNECTED`, `DUPLICATE_NAME`, `INTEGRATION_DISABLED`, `RECONNECT_NEEDED`, `NOT_SUPPORTED` |
| 422 | `INVALID_CONFIGURATION`, `URL_NOT_ALLOWED`, `AUTHENTICATION_FAILED` (on connect) |
| 502 | `SERVER_UNREACHABLE`, `PROVIDER_ERROR` |

## 11. Test accounts, subscriptions, staging

| Provider | Needed | Cost |
|---|---|---|
| iCloud | Apple Account with two-factor sign-in and an app-specific password | free |
| Zoho | Zoho account | free to start; confirm in the server test |
| Nextcloud | a test server on public HTTPS | own hosting |
| Webex | account with a meeting host licence, plus a developer integration | confirm whether a free account is enough |
| Whereby | Whereby Embedded account and API key | free tier: 2,000 participant minutes a month, 30 minutes per meeting; longer sessions need a paid plan |
| Connector | a small reference server we would write | none |
| Built-ins | see [staging-calendar-meeting-setup.md](staging-calendar-meeting-setup.md) | |

Staging scenarios, per provider:

1. Connect with right and wrong credentials; test; reconnect; rotate credentials.
2. Create, reschedule and cancel for an event, an event session, a training lesson, a one-to-one booking and a shared slot.
3. Retry after an outage; resync twice and check there are no duplicates.
4. Revoke access at the provider and check `reconnect_needed`.
5. Disable, disconnect and delete: check links, entries, default and history against section 5.
6. Another business, a staff user and a customer cannot read or change the integration.
7. A server URL pointing at a private or metadata address is refused.
8. Regression: the five built-ins, customer invitations, and the current mobile app.

## Sources for vendor facts

- [Apple: app-specific passwords](https://support.apple.com/102654)
- [Zoho Calendar: CalDAV setup](https://www.zoho.com/calendar/help/setup-caldav-sync.html)
- [Calendly: create event invitee](https://developer.calendly.com/api-docs/calendly-api/scheduled-events/create-event-invitee)
- [Whereby REST API: meetings](https://docs.whereby.com/reference/whereby-rest-api-reference/meetings) and [Embedded pricing](https://whereby.com/information/embedded/pricing)
- [Webex: update a meeting](https://developer.webex.com/blog/update-a-meeting-via-the-webex-rest-api); licence requirement from Cisco community answers, to be confirmed on a test account
