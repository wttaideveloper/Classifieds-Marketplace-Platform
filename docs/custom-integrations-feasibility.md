# Custom calendar and meeting integrations: feasibility

Assessed from the code on 2026-12-28. The first assessment; Apple Calendar and CalDAV have since been built ([custom-calendar-integrations.md](custom-calendar-integrations.md)). Google Calendar, Outlook, Zoom, Google Meet and Microsoft Teams stay as they are.

## Answers

| # | Question | Answer |
|---|---|---|
| 1 | Register providers dynamically | **Partly.** An enterprise can add its own instance of a *supported type* without a deploy. A new type of API needs code |
| 2 | Enterprise credentials, stored securely | **Yes.** Connection tokens are already encrypted per business; custom credentials need a new table and write-only fields |
| 3 | Return custom providers in the current APIs | **Yes**, as extra items with extra fields |
| 4 | OAuth, API token, CalDAV | **Yes.** OAuth and API token are ways to sign in; CalDAV is a calendar protocol (usually with an app password). Signing in alone does not make a provider work: something must still make its API calls |
| 5 | Reuse sync, resync, retry and generation | **Yes.** They only ask an adapter to create, update, delete, refresh and list calendars |
| 6 | Events, Training, Services | **Yes**, all three use one meeting service. Training and the event form also have their own fixed lists to open up |
| 7 | Adapter per provider, or configurable engine | **Calendars:** one CalDAV adapter covers servers that speak CalDAV. **Meetings:** there is no shared standard, so an adapter per vendor, or one connector contract the enterprise implements |

A free-form engine (the enterprise maps any REST API by configuration) is not recommended: sign-in, errors, retries, repeat protection and time zones differ by vendor, and it lets tenants aim our server at any address.

## What has to change first

| Today | Change |
|---|---|
| Fixed lists: `ProviderKey`, `CalendarProviderKey`, training `meeting_provider`, event form options, readiness keys | accept the business's own providers as well |
| `get_provider(key)` reads platform credentials from server settings | built from the business's saved configuration for custom keys |
| Event code **invents a placeholder link** for a provider it does not know (`placeholders_allowed`) | must never happen for a custom provider |
| Provider columns hold 20 characters | custom keys stay within that, e.g. `cx_9f2a4b7c1d3e5f60` |
| **One calendar connection per business** | a custom calendar *replaces* Google or Outlook for that business. Both at once is a schema and sync change |
| Token encryption falls back to `SECRET_KEY` | set a dedicated key before storing enterprise credentials |

## Security needed for enterprise-supplied addresses

`https` only; refuse private, loopback and cloud-metadata addresses after DNS resolution; no redirects; timeouts and a response size limit; secrets never returned or logged; every change audited.

## Proposed API (for agreement, not built)

Owning Enterprise Admin, under `/api/v1`:

| Route | Purpose |
|---|---|
| `GET /integrations/provider-types` | the types that can be added and the form fields of each |
| `POST /integrations/custom` | `{kind: "calendar" \| "meeting", type, name, base_url, auth: {method: "basic" \| "api_token" \| "oauth2", ...}}` |
| `POST /integrations/custom/{id}/test` | check the address and credentials |
| `PATCH` / `DELETE /integrations/custom/{id}` | secrets can be replaced, never read back |

`GET /meetings/providers` and `GET /calendar-sync/status` keep their fields and add, on custom items:

```json
{"provider": "cx_9f2a4b7c1d3e5f60", "label": "Our meeting tool", "custom": true, "type": "connector", "auth_method": "api_token", "status": "connected"}
```

Disconnecting, choosing a default, generating, retrying and resyncing keep the existing routes. OAuth integrations connect through the existing connect routes; API token and password integrations are connected when they are saved.

### Meeting connector contract

The enterprise (or its integrator) exposes these; the platform calls them with the saved token.

| Call | Body | Reply |
|---|---|---|
| `POST {base_url}/meetings` | `{request_id, title, description, start_utc, end_utc}` | `{external_id, join_url, passcode?}` |
| `PATCH {base_url}/meetings/{external_id}` | the same fields | `2xx` |
| `DELETE {base_url}/meetings/{external_id}` | | `2xx` or `404` |

The same `request_id` must not create a second meeting.

## Suggested order

1. Open the fixed lists and provider lookup, with regression tests for the five built-ins.
2. Credential storage, the custom integration API and safe outbound requests.
3. CalDAV calendar adapter.
4. Meeting connector.
5. Vendor adapters, when a client names a platform.

## Available today without any of this

* A merchant can paste any platform's meeting link; a pasted link wins over a generated one.
* Where customer invitations are switched on, customers receive `.ics` invitations, which common calendar apps open.

A read-only calendar subscription feed for the business (not built) would be a much smaller way to show its schedule in other calendar apps.

## Decisions needed

1. Which platforms do the clients actually use?
2. Is a custom calendar a replacement for Google or Outlook, or in addition?
3. Can an enterprise add a provider alone, or does a Super Admin approve it first?
