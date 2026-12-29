# Meetings (retry safety, capacity) and credential verification: API contract

All paths are under `/api/v1`. Responses only **gain** fields; no existing route or field was removed or renamed.
OpenAPI for the routes below: [meeting-capacity-and-verification.openapi.json](meeting-capacity-and-verification.openapi.json).

**Deploy:** `alembic upgrade head` (revision `z7a1e5c9d4f6`). New settings are in `.env.example`.
**Tested** against fake providers on SQLite. No call has been made to Zoom, Google or Microsoft with these changes, and no verification vendor is connected.

---

## 1. No duplicate meetings

| Situation | Behaviour | UI |
|---|---|---|
| Generate pressed again while the meeting is being created | 200, `in_progress: true`, `meeting_link: null`; nothing second is created | Show "Creating…", read again in a few seconds |
| Google Meet / Teams did not answer | Retried safely: the provider recognises the repeat | Nothing |
| Zoom did not answer (timeout, network error, 5xx) | `status: "failed"`, `last_error` says it may still have been created. **No automatic retry** | Show `last_error`; keep the Retry button. The person should check Zoom first |
| Provider refused, or rate limit (429) | As before | As before |

Changed provider calls (same permissions as before): Teams uses `onlineMeetings/createOrGet`; Google sends its own event id.

## 2. Capacity

Seats needed = participants + 1 host seat (`MEETING_CAPACITY_HOST_SEATS`).

| Listing | Participants |
|---|---|
| Event, event session | The event's capacity (or max participants; or the sum of ticket capacities when every ticket has one). A session may set its own lower limit |
| Training live session / lesson | The training's capacity, unless the session sets its own |
| Service | Places in one booking slot |

`capacity` is now on: event and session meetings, training session meetings, service meeting settings and booking meetings (`null` for an in-person booking).

```json
"capacity": { "status": "insufficient", "participants": 200, "required_seats": 201,
              "provider_limit": 100, "limit_source": "provider", "meeting_type": "meeting" }
```

| `status` | Meaning | Suggested UI |
|---|---|---|
| `sufficient` | Fits | Nothing |
| `insufficient` | **Meeting creation is blocked** | Error: upgrade the account, choose another provider, lower the capacity or paste a link |
| `unverified` | The provider did not report a limit | "Capacity could not be verified". Never show it as unlimited |
| `no_listing_limit` | The listing has no capacity | Nothing |
| `not_checked` | No provider chosen or connected | Nothing |

Where `insufficient` applies:

| Action | Result |
|---|---|
| `POST …/generate` | 422 `CAPACITY_EXCEEDS_PROVIDER_LIMIT` |
| `PUT …` (or saving a live lesson) that moves an **existing** meeting to a too-small provider | 422, nothing saved, the old meeting stays |
| Automatic creation (publish, new slot) | Publishing and booking **succeed**. The meeting is `failed`, the business is notified once, the pasted link is used. Created automatically once the numbers fit |
| Saving a draft | Always allowed |

```json
422 { "detail": { "code": "CAPACITY_EXCEEDS_PROVIDER_LIMIT", "message": "…", "provider": "zoom",
                  "participants": 200, "required_seats": 201, "provider_limit": 100 } }
```

**Only Zoom reports a limit.** Google Meet and Teams accounts are always `unverified`, so they are never blocked.
Zoom needs the scope `user:read:settings` (classic apps: `user:read`) on the platform's Zoom app, then the business reconnects. Until then Zoom is also `unverified`.

### Session limit
`PUT /meetings/events/{event_id}/sessions/{session_id}` and `PUT /meetings/trainings/{training_id}/sessions/{session_id}` accept
`participant_limit` (1–100000, or `null` to use the parent capacity). Above the parent capacity, or on a non-session: 422 `INVALID_PARTICIPANT_LIMIT`.
It only decides whether the meeting account is big enough. It does not limit registration.

### Account limits and connection test (Enterprise Admin)
| Route | Returns |
|---|---|
| `GET /meetings/providers/{provider}/capabilities?refresh=true` | `connection_status`, `meeting_types`, `participant_limit`, `limit_source`, `webinar{supported, participant_limit, creation_available}`, `host_seats`, `checked_at`, `last_error` |
| `POST /meetings/providers/{provider}/test` | `ok`, `connection_status`, `error_code`, `message`, `checked_at`. 409 when not connected |

## 3. Webinars
One capacity rule serves events, trainings and services, and already takes a webinar limit. Zoom's webinar licence and size are reported.
**Creating webinars is not built** (`creation_available: false`).

## 4. Adding a meeting provider
Unlike custom calendars, this needs code, not only configuration: one adapter class (`app/services/meeting_providers/`: connect, create, update, delete,
and optionally `check`, `capabilities`, `idempotent_create`), its registration, its key and label, and the platform's app credentials.
No new provider was added. A provider that cannot repeat a create safely is handled like Zoom.

---

## 5. Credential verification (Super Admin)

Automated and hand-recorded results are separate (`source`), advisory, and **never change an application**.
**No real vendor is integrated.** Until one is, every vendor shows `not_configured`, apart from the test sandbox.

### Vendor catalog
| Route | Purpose |
|---|---|
| `GET /physicians/verification-vendors` | `{items: [Vendor], adapters: [...]}` |
| `PUT /physicians/verification-vendors/{vendor}` | Create or change. Send only what changes. `label` and `kind` are required on create |
| `POST /physicians/verification-vendors/{vendor}/test` | `{ok, message, mode, checked_at}` |
| `GET /physicians/verification-vendors/audit?vendor=&page=&page_size=` | Who changed, rotated or tested |

```json
PUT /physicians/verification-vendors/sandbox
{ "label": "Test sandbox", "kind": "licence", "adapter": "sandbox", "enabled": true, "mode": "test",
  "countries": ["IN"], "professions": [], "credential_types": ["licence"], "credential_tracks": [],
  "config": { "outcome": "verified" }, "limitations": "Checks nothing", "cost_note": "Free" }
```

- `kind`: `licence` | `education` | `identity`. `credential_types`: `licence` | `qualification` | `certification` | `registration`.
- Empty scope lists mean "any". `professions` are profession keys, `credential_tracks` free text matched without case.
- `secrets` is write-only and merged: a new value rotates it, `null` removes it. Stored encrypted; the response lists only `secrets_set`.
- Build the settings form from the adapter's `fields`; `shared_fields` is what would be sent to the vendor.
- Vendor `status`: `ready` | `disabled` | `not_configured`.
- **Sandbox:** appears only when the server has `PROVIDER_VERIFICATION_SANDBOX_ENABLED=true` (test servers). `config.outcome` picks the result. Test mode only.

### Checks on an application
| Route | Purpose |
|---|---|
| `GET /physicians/applications/{id}/checks` | `{consent, vendors: [covering vendors], items: [checks, newest first]}` |
| `POST /physicians/applications/{id}/checks` | Body `{vendor, credential_type, credential_track?}`, header `Idempotency-Key`. 202, `status: "pending"` |
| `GET /physicians/applications/{id}/checks/{check_id}` | Poll until not `pending` |
| `POST /physicians/applications/{id}/checks/{check_id}/retry` | Only `error` / `unable_to_verify`. New check with `retry_of` |

```json
{ "check_id": "…", "application_id": "…", "source": "automated", "vendor": "sandbox", "credential_type": "licence",
  "credential_track": null, "mode": "test", "test": true, "status": "verified", "reference_id": "SANDBOX-1A2B3C4D",
  "summary": "Test result from the sandbox. Nothing was checked with any registry.", "error": null,
  "consent": { "given": true, "given_at": "…", "notice_version": "2026-12-draft" }, "advisory": true,
  "requested_by": "…", "requested_at": "…", "completed_at": "…", "attempt": 1, "retry_of": null, "can_retry": false }
```

**Label `test: true` clearly in the UI: it is not a verification.**

| `status` | Meaning |
|---|---|
| `not_configured` | The vendor cannot run checks (catalog and `vendors[].status`) |
| `pending` | Running. After `PROVIDER_VERIFICATION_TIMEOUT_SECONDS` (120) it becomes `error` |
| `verified` / `not_verified` | The vendor's answer |
| `unable_to_verify` | The vendor could not decide, or consent was withdrawn before sending |
| `error` | The vendor failed or did not answer |

| Error `detail.code` | When |
|---|---|
| 404 `VENDOR_NOT_FOUND`, `CHECK_NOT_FOUND` | |
| 409 `VENDOR_DISABLED`, `VENDOR_NOT_CONFIGURED`, `VENDOR_NOT_SUPPORTED` (`reason`: country, profession, credential_type, credential_track) | |
| 409 `CONSENT_REQUIRED` | The applicant has not agreed to `credential_verification` |
| 409 `CHECK_IN_PROGRESS` (`check_id`), `IDEMPOTENCY_KEY_REUSED`, `NOT_RETRYABLE` | |
| 422 `INVALID_CONFIGURATION`, `INVALID_VENDOR_KEY`, `UNKNOWN_ADAPTER`, `MODE_NOT_SUPPORTED` | Catalog |

**Manual recording** (`POST …/credential-check`) is unchanged and now also accepts `credential_type` and `credential_track`.
In the new list its `inconclusive` reads `unable_to_verify`. The older `GET …/verification` is unchanged and does not list automated checks.

## 6. Vendor decisions still open

| Vendor / registry | What was found (public pages, not confirmed with the vendor) |
|---|---|
| WES | Evaluates education credentials, not licences. No public query API found |
| US NPPES NPI Registry | Public read-only API. CMS states an NPI is not a licence check |
| Nursys e-Notify (US nurses) | SOAP API for institutions that employ nurses, no charge; credentials from Nursys, passwords rotate every 90 days |
| GMC (UK), AHPRA (Australia), NMC and state councils (India) | Not researched |

Needed for each real vendor, before its adapter is written: a named owner for the account and contract, API documentation, sandbox access,
cost, the fields it needs, what may be stored, and the consent wording.
