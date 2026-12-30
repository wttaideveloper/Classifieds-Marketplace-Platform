# Custom calendars (Apple Calendar and CalDAV)

For the Enterprise Admin and Super Admin frontends. A business can use Apple Calendar or another CalDAV calendar **instead of** Google Calendar or Outlook.
It has one connected calendar at a time. Google and Outlook work as before.

All paths start with `/api/v1`.

**Deploy:** `alembic upgrade head` (revision `w4d8b2f6a1c9`, three new tables). The server calls CalDAV servers directly on port 443 or 8443 (proxy
settings are not used). Set a dedicated `MEETING_TOKEN_ENCRYPTION_KEY` before businesses save passwords; changing it later makes every calendar and meeting
connection reconnect.

**Not yet tried with a real account.** The adapter follows the CalDAV standard and is tested against a fake server. The connection reaches Apple's server,
but no sign-in, write or delete has been done with a real one.

## Who can do what

| | Enterprise Admin | Super Admin | Staff, customers |
|---|---|---|---|
| Add, change, test, connect, disconnect, delete | own business | no | no |
| Read integrations and activity | own business | any, with `?tenant_id=` | no |
| Switch a type on or off for the platform | no | yes | no |

An approved individual provider with portal access is the Enterprise Admin of their own business, so they use the same routes. No Super Admin approval is needed.

## Routes

| Method and path | Purpose |
|---|---|
| `GET /integrations/provider-types` | what can be added: `fields`, `presets`, `capabilities` |
| `GET /integrations/custom`, `GET /integrations/custom/{id}` | saved integrations |
| `POST /integrations/custom` | add (does not connect) |
| `PATCH /integrations/custom/{id}` | `name`, `config`, `secrets`, `enabled` |
| `POST /integrations/custom/{id}/test` | check address and password, changes nothing |
| `POST /integrations/custom/{id}/connect` | `{"secrets"?: {...}, "replace_current"?: false}` |
| `POST /integrations/custom/{id}/disconnect` | stop syncing and wipe the password |
| `DELETE /integrations/custom/{id}` | disconnect and remove; history is kept |
| `GET /integrations/custom/{id}/activity` | who did what |
| `PUT /integrations/admin/provider-types/{type}` | Super Admin: `{"enabled": false}` |

## Flow

1. `GET /integrations/provider-types` and build the form from `fields`. Offer the `presets`: `icloud` (address filled in) and `other`.
2. `POST /integrations/custom`

```json
{ "type": "caldav", "name": "Clinic iCloud", "preset": "icloud",
  "config": { "username": "clinic@example.com" },
  "secrets": { "password": "<app-specific password>" } }
```

```json
{ "integration_id": "2c9a7f10-…", "type": "caldav", "kind": "calendar", "provider": "caldav", "name": "Clinic iCloud", "preset": "icloud",
  "status": "not_connected", "enabled": true, "type_enabled": true, "secret_set": true,
  "config": { "server_url": "https://caldav.icloud.com", "username": "clinic@example.com" },
  "account_email": null, "account_name": null, "calendar_id": null, "calendar_name": null,
  "connected_at": null, "last_tested_at": null, "last_error": null }
```

3. `POST /integrations/custom/{id}/connect`. If another calendar is connected you get 409 `ALREADY_CONNECTED`; after the admin agrees, send
   `{"replace_current": true}`. The new details are checked first, so a failed switch keeps the current calendar.
4. Choose the calendar with the existing `GET /calendar-sync/calendars` and `PUT /calendar-sync/settings`. The first writable one is chosen at connect.
5. `POST /calendar-sync/resync` writes the upcoming appointments and sessions.

**Apple:** the Apple Account needs two-factor sign-in, and the password is an
[app-specific password](https://support.apple.com/102654). Changing the Apple Account password revokes it, and the business then has to enter a new one.

## What the existing calendar routes show

`GET /calendar-sync/status`: `provider` is `"caldav"`, `provider_label` is the integration's name, and `integration_id` is new. **`provider` is now plain
text; do not treat it as a closed list of `google` / `microsoft`.** `providers` still lists only Google and Outlook. Sync items carry `provider: "caldav"`.

`items`, `resync`, `retry`, `settings` and `DELETE /calendar-sync/connection` work as before. Which appointments and sessions are synced is unchanged, and
customer invitations do not depend on the business calendar.

## Behaviour

| Case | What happens |
|---|---|
| Password revoked or changed | status `reconnect_needed`, admins notified. `PATCH {"secrets": {...}}` checks and restores it |
| Entry deleted in the calendar | `missing_externally`; `POST /calendar-sync/items/{id}/retry` recreates it |
| Entry edited in the calendar | the next change from the platform replaces the whole entry, including reminders added there |
| Server address or user name changed | the password must be sent again; resync writes to the new account |
| `enabled: false` | existing entries are still updated and removed; nothing new is added |
| Type switched off by Super Admin | no new ones and no connecting; connected calendars keep syncing |
| Disconnect or delete | entries stay in the calendar, password wiped |
| Another calendar chosen, then resync | entries move to the new one (as with Google and Outlook) |
| Server stores an entry under its own name | that name is kept; an entry is also found by its UID |

## Test result and errors

`POST .../test` always answers 200 for a saved integration of an enabled type:

```json
{ "ok": false, "code": "AUTHENTICATION_FAILED", "message": "The server did not accept the user name and password",
  "retryable": false, "calendars_found": 0, "tested_at": "2026-12-28T10:15:00" }
```

A failed test also has `diagnostics` (it is `null` when the test passes). It never holds the user name or password:

```json
"diagnostics": { "password_source": "saved", "username_is_email": true, "password_is_app_specific_format": true,
                 "step": "sign_in", "host": "caldav.icloud.com", "http_status": 401 }
```

| Field | Meaning |
|---|---|
| `password_source` | `saved`, or `request` when `secrets.password` was sent with the test |
| `username_is_email` | The user name has an `@` |
| `password_is_app_specific_format` | iCloud only: the password looks like `xxxx-xxxx-xxxx-xxxx` (lower-case letters) |
| `step` | `sign_in`, `find_calendar_home` or `list_calendars` |
| `host`, `http_status` | Which server answered, and what. Absent when no server answered |

`AUTHENTICATION_FAILED` means the server answered 401.

Other errors: `{"detail": {"code": "...", "message": "...", "errors": [{"field": "...", "message": "..."}]}}` (`errors` only for field problems). A
malformed request body gets the usual 422 list, without repeating what was sent.

| Status | Codes |
|---|---|
| 403 | wrong role (text `detail`) |
| 404 | `INTEGRATION_NOT_FOUND`, `UNKNOWN_PROVIDER_TYPE`, `NOT_CONNECTED` |
| 409 | `PROVIDER_TYPE_DISABLED`, `INTEGRATION_DISABLED`, `ALREADY_CONNECTED`, `DUPLICATE_NAME` |
| 422 | `INVALID_CONFIGURATION`, `URL_NOT_ALLOWED`, `CREDENTIALS_REQUIRED`, `AUTHENTICATION_FAILED`, `NOT_CALDAV`, `NO_WRITABLE_CALENDAR` |
| 502 | `SERVER_UNREACHABLE`, `PROVIDER_ERROR` |

## Limits

- Outbound only: changes and busy times in the calendar are not read.
- Sign-in with a user name and password (Basic). Servers that require Digest or OAuth do not work.
- The server must have a public address and a valid certificate, on port 443 or 8443. A server inside a private network cannot be used.
- A server that redirects to a different host name is refused (Apple's own `*.icloud.com` servers are allowed): enter the final address.
- Sync items have no `error_code` / `retryable` yet; `last_error` is text.
- `GET /integrations/readiness` does not list CalDAV: it needs no platform credentials.
