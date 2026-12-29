# Verification and meeting integrations: what exists, what is new, what needs a decision

> **Update, later on 2026-12-29:** this is the assessment as it stood before the build. The duplicate-meeting fixes, capacity **blocking** (replacing "warn only"),
> the connection test, capabilities and the verification vendor framework are now built: see [meeting-capacity-and-verification.md](meeting-capacity-and-verification.md)
> and [meeting-and-calendar-open-items.md](meeting-and-calendar-open-items.md).

Answer to the "Pending Marketplace Backend Requirements" request. Checked against the code on 2026-12-29.
**Nothing in the "proposed" sections is built.** Vendor limits come from public documentation, not from tests on real accounts.

**Have** = works in the backend today. **Partly** = some of it works. **New** = not there.

## Summary

| Area | State | Biggest blocker |
|---|---|---|
| 1. Credential verification | Partly: consent, manual recording, advisory only | No verification vendor is chosen, and we have no API access to any |
| 2. Meeting providers | Mostly there for Zoom, Google Meet, Teams | Connection test and per-Enterprise controls are missing |
| 3. Transcription | New | Consent and retention decisions; Teams needs a change to how meetings are made |
| 4. Capacity and webinars | Partly: booking limits are enforced, provider limits are never checked | Google Meet and Teams limits may have to be typed in by hand |

## Two problems in today's meeting code

Found while checking. Both come from reading the code; neither was reproduced.

1. **Two simultaneous "Generate" requests can create two meetings** at the provider. There is no lock around the create call.
2. **A timeout is retried at once.** If Zoom or Teams created the meeting but answered too slowly, the retry makes a second one.

Both should be fixed first. They need no product decision.

## 1. Credential verification

| Requirement | State | Detail |
|---|---|---|
| Vendors by country, profession, track, type | New | Country rules and professions are already Super Admin settings. There is no vendor list and no "credential track" |
| Manual fallback | Have | `POST /physicians/applications/{id}/credential-check`, when `PROVIDER_CREDENTIAL_PROVIDER=manual` |
| Vendor support and status shown to admins | New | Only the one server setting (`none` or `manual`) |
| Server-side vendor credentials, test/production, connection test, rotation | New | |
| Start and read a check, per application **and credential** | Partly | Checks are per application. No credential is named |
| Statuses | Partly | Today `pending`, `verified`, `not_verified`, `inconclusive` |
| Async, retries, timeouts, idempotency | New | Recording the same result twice makes two rows |
| Advisory by default | Have | A check never approves, rejects or blocks |
| Consent | Have | Per purpose, with wording version, time, IP and withdrawal. **The wording is a draft awaiting legal** |
| Retention, deletion, residency | New | Nothing deletes applicant documents or results on a schedule |
| Audit | Partly | Checks, consents and decisions are in the application history. No configuration audit |

Scope today: **individual provider applications only**, reviewed by the Super Admin. Enterprise applications have no such check.

### WES and licensing registries

| Source | What it answers | API |
|---|---|---|
| WES | Is this **education** credential genuine, and what is it equivalent to? Not a licence to practise | I found no public API for a third party to query a report. Ask WES |
| US NPI Registry | Does this provider identifier exist? CMS says an NPI is **not** a licence check | Public, read-only |
| Nursys e-Notify (US nurses) | Licence and discipline status | SOAP API for institutions that employ nurses. Ask whether a marketplace qualifies |
| GMC (UK), AHPRA (Australia), NMC (India), others | Licence or registration | Not confirmed. Check each once the countries are chosen |

## 2. Meeting providers

| Requirement | State | Detail |
|---|---|---|
| Provider list and default, returned by API | Have | `GET /meetings/providers` |
| Enterprise connects its own account | Have | OAuth, tokens encrypted |
| Enterprise uses its own app keys | New | All Enterprises use the platform's app credentials (server settings) |
| Reconnect, update access, disconnect | Have | Updating means signing in again |
| Test a connection | New | A dead connection shows only when a call fails |
| Activity history | Have | `GET /meetings/audit` |
| Availability controls | Partly | Platform-wide switch per provider, business default, automatic on/off. No per-Enterprise block |
| Create, update, cancel, retry in Events, Training, Services | Have | Programs have no meeting fields |
| Add instances without frontend changes | Partly | Custom integrations exist for **calendars** only (CalDAV). Meetings: one account per provider per business, three fixed providers |
| New provider types | New | Each needs a backend adapter |
| Server-side permission checks | Have | Same API for web, mobile and direct calls |

## 3. Transcription

All new. The existing speech-to-text is for **chat voice messages**, not meetings.

| Provider | What is needed | Limits found |
|---|---|---|
| Zoom | Cloud recording on; new permission `cloud_recording:read:meeting_transcript`; Enterprise reconnects | Plan needed for cloud recording: to confirm |
| Google Meet | Transcription turned on in the meeting; new permission; reconnect | Business Standard/Plus, Enterprise Starter/Standard/Plus, Teaching and Learning Upgrade, Education Plus, Workspace Individual. Entries are deleted **30 days** after the call, so we must copy them |
| Microsoft Teams | `OnlineMeetingTranscript.Read.All`, work or school account; reconnect | **Does not work for meetings made the way we make them.** Microsoft excludes meetings not attached to a calendar event. A tenant can also switch access off |

Proposed storage, the same for all providers: one transcript per meeting occurrence (so bookings sharing a meeting never duplicate it), made of segments `{start_ms, end_ms, speaker, text}` with `speaker` empty when unknown. It is linked to the booking or slot, event or session, or lesson. It is encrypted, kept after a disconnect until retention expires, and visible only inside its own business.

## 4. Capacity and webinars

What is enforced today:

| Module | Limit | Per session? |
|---|---|---|
| Events | `capacity`, `max_participants`, ticket capacity | No. Sessions have no limit field |
| Training | `capacity` for the whole training | No. Live lessons have no limit field |
| Services | `max_participants` per time slot; seats of all bookings in the slot are added up | Yes |

So the combined head count of a shared service meeting is already capped. **What is missing is comparing those limits with what the provider allows.** An empty event or training capacity means unlimited.

| Capability | Zoom | Google Meet | Teams |
|---|---|---|---|
| Participant limit readable | Yes, from user settings (`meeting_capacity`; needs a new permission) | I know of no API: declared by the Enterprise | Same as Meet |
| Webinars | Webinar capacity is readable; needs the webinar add-on | No webinar creation | A separate webinar API exists; not researched |
| Separate host link | Zoom returns one; we do not store it | Not researched | Not researched |

Webinar creation, registration and presenter roles are new work.

## Proposed contract (for agreement, not built)

All under `/api/v1`.

### Who owns each setting

| Setting | Owner | State |
|---|---|---|
| Meeting provider on/off for the platform | Super Admin | Have |
| Platform app credentials | Platform operator (server settings) | Have |
| Connect account, default provider, automatic links | Enterprise Admin | Have |
| Provider or pasted link on a listing | Enterprise Admin or Provider of that business | Have |
| Custom calendar types on/off | Super Admin | Have |
| Verification vendors, credentials, effect of results | Super Admin only | Proposed |
| Transcription allowed; longest retention | Super Admin | Proposed |
| Transcription on; shorter retention | Enterprise Admin | Proposed |
| Declared participant limit | Enterprise Admin | Proposed |
| Capacity rule: warn or block | Super Admin | Proposed |
| Consent wording | Legal, released by the platform operator | Partly |

### Routes

| Route | Purpose |
|---|---|
| `GET /physicians/verification-vendors`, `PUT .../{vendor}` | List, configure. Secrets are write-only |
| `POST /physicians/verification-vendors/{vendor}/test` | Connection test |
| `GET /physicians/verification-vendors/audit` | Configuration history |
| `POST /physicians/applications/{id}/checks` with header `Idempotency-Key` | Start a check, returns 202 |
| `GET /physicians/applications/{id}/checks`, `.../{check_id}` | Status and result |
| `POST /physicians/verification-vendors/{vendor}/webhook` | Vendor callback, signature verified, only for vendors that send one |
| `POST /meetings/providers/{provider}/test` | Connection test |
| `GET /meetings/providers/{provider}/capabilities` | What the connected account can do |
| `PUT /meetings/transcription-settings` | Turn on, retention |
| `GET /meetings/transcripts?resource_type=&resource_id=`, `.../{id}`, `POST .../{id}/retry` | Read and retry |

### Statuses

* Check: `not_configured`, `pending`, `verified`, `not_verified`, `unable_to_verify`, `error`. The existing manual route keeps `inconclusive`; the new routes report it as `unable_to_verify`.
* Transcript: `not_enabled`, `waiting`, `processing`, `available`, `unavailable`, `failed`.

### Examples

```json
POST /physicians/applications/{id}/checks
{"vendor": "nursys", "credential": "licence"}

202
{"check_id": "…", "status": "pending", "vendor": "nursys", "credential": "licence",
 "reference_id": null, "requested_at": "2026-12-29T10:00:00Z", "completed_at": null, "summary": null}
```

```json
GET /meetings/providers/zoom/capabilities
{"provider": "zoom", "meeting_types": ["meeting"], "participant_limit": 300, "limit_source": "provider",
 "webinar": {"supported": false, "participant_limit": null}, "transcripts": {"supported": true, "enabled": false},
 "separate_host_link": true, "checked_at": "2026-12-29T10:00:00Z"}
```

`limit_source` is `provider`, `declared` or `unknown`. The frontend must treat `unknown` as "cannot be verified", not as unlimited.

### Errors

New routes and checks return `{"detail": {"code", "message"}}`:

`VENDOR_NOT_CONFIGURED`, `VENDOR_DISABLED`, `VENDOR_NOT_SUPPORTED`, `CONSENT_REQUIRED`, `CHECK_IN_PROGRESS`, `CAPACITY_EXCEEDS_PROVIDER_LIMIT` (with `required`, `limit`), `MEETING_TYPE_NOT_SUPPORTED`, `CAPABILITY_UNVERIFIED`, `TRANSCRIPTION_NOT_AVAILABLE`.

Existing meeting routes keep their plain text `detail`.

### Retries, timeouts, audit

* Meetings today: 20 second timeout, one immediate retry, then background retries up to 5 attempts.
* Proposed for checks: the same `Idempotency-Key` returns the same check; one check in progress per application, vendor and credential; a timeout ends as `error` and is retried by a person.
* Audited: configuration changes, check start, retry, result, reviewer override, transcript reads and deletions. Secrets and transcript text are never logged.

### Compatibility promises

* Existing Zoom, Google Meet, Teams, manual verification and one-to-one appointment flows behave as now. New response fields are only added.
* Capacity starts as **warn only**. Nothing already published is blocked.
* No Enterprise is asked to reconnect unless it turns on a feature that needs a new permission.
* Automated results stay advisory unless the Super Admin chooses otherwise, and never approve or reject by themselves.

## Decisions needed

| # | Question | Suggested answer |
|---|---|---|
| 1 | Which vendors, countries and professions first? Who gets the contracts and test keys? What is a "credential track"? | Start with one vendor |
| 2 | May a failed check block approval? | No. Advisory |
| 3 | What may be sent to a vendor, and the consent wording (legal) | Name, registration number, issuer, country; documents only if required |
| 4 | Retention and data residency for documents, results and transcripts (legal) | Needed before transcripts are built |
| 5 | Who may read a transcript, and how are participants told or asked? | Enterprise Admin and the assigned Provider; everyone told before joining |
| 6 | For Teams transcripts, may we create meetings as calendar events? It adds a permission and puts an entry in the host's calendar | Only for businesses that turn transcripts on |
| 7 | Capacity: warn or block? Does a hybrid event's in-person audience count? How many host seats to reserve? | Warn first; count everyone unless an online limit is added; reserve 1 |
| 8 | Do event sessions and live lessons need their own limits? | Only if registration is per session |
| 9 | Several accounts per provider, or Enterprise-owned app keys? | Not now |
| 10 | Are webinars needed, and on which provider? Any new providers? | Name the client need first |

## Sandbox and testing

* Meetings: developer apps and test accounts for Zoom, Google Workspace and Microsoft 365. Setup: [staging-calendar-meeting-setup.md](staging-calendar-meeting-setup.md). Transcripts and webinars need **paid** plans that include them.
* Verification: depends on the vendor. Until one is chosen, only the manual route can be tested.
* Set a dedicated `MEETING_TOKEN_ENCRYPTION_KEY` before storing more secrets. Without it, `SECRET_KEY` is used, and changing the key later means everyone reconnects.

## Suggested order

1. Fix the two duplicate-meeting problems.
2. Connection test, capabilities and capacity warnings.
3. Verification settings and check workflow with the manual option, then the first real vendor.
4. Transcripts, after decisions 4 to 6.
5. Webinars and host links.

## Sources

* [Microsoft Graph: list transcripts](https://learn.microsoft.com/en-us/graph/api/onlinemeeting-list-transcripts?view=graph-rest-1.0)
* [Google Meet API: artifacts](https://developers.google.com/workspace/meet/api/guides/artifacts) and [editions with transcripts](https://support.google.com/meet/answer/12849897)
* [Zoom Users API](https://developers.zoom.us/docs/api/users/) and [granular scopes](https://developers.zoom.us/docs/integrations/oauth-scopes-granular/)
* [NPPES NPI Registry API](https://npiregistry.cms.hhs.gov/api-page)
* [Nursys e-Notify API specification](https://www.nursys.com/_assets/docs/Nursys%20e-Notify%20File%20and%20API%20Specifications%20v2.1.8.pdf)
* [WES: electronic academic records](https://www.wes.org/resource-library/blog/credential-advice/send-electronic-academic-records/)
