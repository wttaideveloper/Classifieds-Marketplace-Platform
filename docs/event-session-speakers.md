# Event session speakers and the Provider calendar

For the web and mobile developers. Paths start with `/api/v1`. The OpenAPI contract of the affected endpoints is in `event-session-speakers-openapi.json`.

**Deployment:** this is in the repository only until it is deployed. It needs no database migration (sessions are stored as JSON). Tested on SQLite with a fake identity service, not on staging.

## 1. The field

| | |
|---|---|
| Name | `speaker_user_id` (optional), on each session |
| Value | the member's **global `userId`** from `GET /api/v1/tenant/members`, **not** the membership `id` |
| `speaker` | stays: the name shown to people. If you send the id without a name, the account's name is filled in |

Same field on all four writes:

```jsonc
// POST /events   and   PUT /events/{event_id}
{ "sessions": [ { "id": "48793b74-…", "title": "sesh1 for provider", "session_date": "2027-01-12", "start_time": "10:00", "end_time": "11:00",
                  "speaker": "enzo provider", "speaker_user_id": "3c11fffd-8022-4c3e-a7d4-ed872a8710bb" } ] }

// POST /events/{event_id}/sessions   and   PUT /events/{event_id}/sessions/{session_id}
{ "speaker": "enzo provider", "speaker_user_id": "3c11fffd-8022-4c3e-a7d4-ed872a8710bb" }
```

### What happens to the link on an edit

| You send | Result |
|---|---|
| a `speaker_user_id` | linked (checked if new or changed) |
| `speaker_user_id: null` | link removed |
| no `speaker_user_id`, same `speaker` name | link **kept** |
| no `speaker_user_id`, a different `speaker` name | link removed |

`PUT /events/{event_id}` replaces the whole `sessions[]`, so keep sending each session's `id`. A session without its id is treated as new.

**Send `speaker_user_id: null` when the user switches to a typed (guest) speaker**, even if the name looks the same.

### Who can be linked

An **active** member of the business that owns the event, with a provider, staff or admin role (`provider`, `internal_user`, `staff`, `admin`, `tenant_admin`, `tenant_owner`, `enterprise_admin`). Learners and external users cannot.

| Status | `detail.code` | `detail.reason` |
|---|---|---|
| 422 | `SPEAKER_NOT_ELIGIBLE` | `membership_id_sent`, `not_a_member`, `membership_inactive`, `role_not_eligible`, `invalid_id` (embedded `sessions[]`), `event_has_no_business` |
| 503 | `SPEAKER_CHECK_UNAVAILABLE` | the member list could not be read |

On either error nothing is saved, including the other changes in that request. An unchanged link is not re-checked.

## 2. Responses

`speaker_user_id` is on the sessions in `GET /events/{id}`, `GET /events/{id}/sessions` and the create and edit responses. A session with no link has no `speaker_user_id`.

It is returned **only to the owning business and the Super Admin**. Customers, other businesses and anonymous readers get the speaker's name without the id.

## 3. Existing sessions

Sessions that only have a name keep working and stay name-only. They are **not** matched to accounts automatically (a name is not proof of identity). To put them in a Provider's calendar, select the speaker again and save.

## 4. Calendar

`GET /calendar?date_from=&date_to=&timezone=`. For a Provider (`scope: "assigned"`), events now appear when the Provider is the linked speaker of at least one session:

| `kind` | What | `id` |
|---|---|---|
| `event` | the parent event's whole start to end, once | `event:<event_id>` |
| `event_session` | each session linked to this Provider | `event_session:<event_id>:<session_id>` |

```json
{ "id": "event_session:806f795b-…:48793b74-…", "module": "event", "kind": "event_session", "title": "sesh1 for provider", "subtitle": "testevent",
  "event_id": "806f795b-33a9-47c9-b179-b69abb3475fe", "session_id": "48793b74-ac77-4d0f-8f15-3405595be627",
  "provider_id": "3c11fffd-8022-4c3e-a7d4-ed872a8710bb", "provider_name": "enzo provider",
  "starts_at": "2027-01-12T10:00:00+05:30", "ends_at": "2027-01-12T11:00:00+05:30", "timezone": "Asia/Kolkata", "source_timezone": "Asia/Kolkata" }
```

(Other entry fields are unchanged.)

- The event must be **published** or **completed** (cancelled with `include_cancelled=true`).
- Times: `session_date` + `start_time` are read in the **event's** time zone and returned in the requested `timezone`. `start_time` must be 24-hour `HH:MM`; a session without a usable start time cannot be placed (the parent event still shows). Without `end_time` it counts as one hour.
- The parent `event` entry shows on every day of the event, also days without the Provider's session.
- Meeting links are never in the feed.
- Other Providers' sessions and events where the Provider is not linked are not returned. Asking for another Provider with `provider_id` returns nothing.

**Enterprise Admin and Super Admin:** the same entries as before (every session). Linked sessions now carry `provider_id` / `provider_name` of the speaker, and `provider_id=` now filters events too (that Provider's sessions plus their parent events).

## 5. A limit to know about

The calendar shows a Provider only what they are assigned to. The **existing event pages and APIs are unchanged**: any Provider of a business can already open, and edit, all of that business's events. Being a speaker neither adds to nor limits that. If Providers should only manage their own events, that is a separate permission change.

## 6. Checking the live example

1. Deploy.
2. As Enterprise Admin, edit `testevent` (`806f795b-…`), select **enzo provider** for `sesh1 for provider` and save with `speaker_user_id`.
3. Make sure the event is published.
4. As the Provider, call `GET /calendar` for the session's date: expect one `event` and one `event_session`.
