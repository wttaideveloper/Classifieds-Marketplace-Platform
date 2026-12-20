# Calendar Sync and Meeting findings: answers and API changes

For the frontend team. Backend changes are in code and covered by tests with fake providers; **not yet deployed or run against real Google, Zoom or Outlook**.

## Enterprise detail returning 500

`GET /api/v1/enterprises/{id}` failed for an enterprise created by approving an individual practitioner: it was stored with status `approved`, which the
response does not allow (`draft`, `active`, `inactive`). Approval now stores `active`, a migration fixes existing rows, and any other unexpected value is shown
as `draft` instead of failing. The enterprise list was affected the same way.

## 1 and 3. Duplicate Google Calendar entries, resync

- **Cause:** Google Meet creates its own Google Calendar event, and Calendar Sync created a second one.
- **Now:** when both use the same Google account and its primary calendar, there is one entry, with the meeting link and the booking or registration details.
- **Still two entries:** if the meeting account differs from the calendar account, or sync writes to a non-primary calendar. A meeting for the whole event, on an
  event that has sessions, also stays as its own entry spanning the event.
- **Existing duplicates:** run a manual resync after deployment. It covers upcoming entries only.
- **Service slot and booking entries:** intentional. A one-to-one service has one entry per booking; a group service has one entry per time slot. No change.
- Creating, editing or removing a meeting now updates the calendar entry; before, it did not.
- External calendar ids are still kept on resync. The one exception: when the sync takes over the Meet event, the item's `external_id` changes to that event's id.

## 2. Meeting links in calendar entries

The business's calendar entries now have the link and passcode. Customer invitations and customer `.ics` files never do.

## 4. ICS export

- Online entries now have `LOCATION: Online` and a joining instruction.
- The link and passcode are included only when the signed-in caller is staff of the owning business, so call the download with the user's token.
- Parent event plus each session is the current design and is unchanged. It does show the event's span alongside its sessions; if sessions only is preferred,
  tell us.

## 5. Invitation e-mails

The time is now written in the booking's, event's or training's time zone (for example `17 Dec 2026, 09:00 IST`). ICS timestamps are unchanged. Events say
"event registration" and trainings say "course enrolment" instead of "booking".

## 6. Guest access

There is **no guest joining flow**. Registration and checkout need a signed-in user. Someone registered by e-mail must sign in or sign up with that same address.

Join-time rules:
| Type | Link given to the customer |
|---|---|
| Service booking | by the server only from 10 minutes before the start |
| Event, Training | as soon as it exists; `join_opens_at` / `can_join_now` (15 minutes before) are for the app to apply |

Also note: the business's **Send reminder** e-mail for an event includes the event's meeting link. This was not changed. Say if it should be removed.

A guest flow (a personal, expiring join link) would be new work and needs a product decision.

## 7. Training

- Scheduled curriculum Live lessons now sync to the business calendar, send enrolled learners invitations, get their own meeting and appear in the Training
  ICS and in `GET /api/v1/calendar`.
- `session_id` in the meeting API = the lesson id (`sections[].lessons[].id`), or the standalone live session id.
- Automatic creation: on publish, and when a lesson is added or changed on a published training. Details of start time, duration and instructor:
  `docs/meetings-api.md`, section 5b.
- Customer access: the course content, or `GET /api/v1/meetings/my/trainings/{training_id}`.
- Provider visibility: the in-app calendar shows a Provider the lessons they instruct. The external Google/Outlook connection is one per business; there is no
  per-provider external calendar.
- **Trainings already published:** save the training (curriculum) once after deployment to create meetings, entries and invitations for upcoming lessons. This
  e-mails the enrolled learners. A calendar resync alone adds the entries but creates no meetings and sends no invitations.

## 8. Meeting API

| Question | Answer |
|---|---|
| `link_source: "manual"` with `auto_generate: true` | Intentional. `auto_generate` is the saved preference; `link_source` is what is in use. A pasted link wins |
| `generated_at` without a time zone | Fixed: UTC with `Z` |
| Session with no meeting of its own, event has one | The attendee joins with the event's meeting |

**Contract changes (all additive except where noted):**
- `GET /events/{id}/sessions/{session_id}/meeting-link`: `meeting_link` now falls back to the event's; new `meeting_scope`: `session` | `event` | `null`.
- Training meeting endpoints: `session_id` accepts a lesson id; new `kind: "training_lesson"`.
- Calendar sync items: new `resource_type: "training_lesson"`.
- `GET /api/v1/calendar`: lessons appear as `training_session` entries with `session_id` = lesson id and entry `id` = `training_session:{training_id}:{lesson_id}`.

## Who can read a training's meeting links (changed)

The joining details are `meeting_link`, `join_url`, `meeting_id`, `meeting_passcode`, `access_information` and `join_meta`.

| Caller | Gets them |
|---|---|
| The owning business (Enterprise Admin, Provider), Super Admin | yes |
| Learner with an active, unexpired enrolment in a published or completed training | yes, except lessons still locked for them |
| Anyone else, including other businesses' staff and signed-out visitors | `null` (`/meeting-link`: 403) |

Applies to the training list and search (learners get links inside the course, not from the list), detail, `/sections`, single lesson, `/content`,
`/live-sessions`, `/meeting-link`, and `next_session` in the enrolment answer (no link while the enrolment is pending).

**Frontend:** send the sign-in token on `GET /trainings` in merchant screens; without it the business's own links come back `null`. Never save a form that
was loaded without the token.

## Deployment

Run `alembic upgrade head` (two new revisions: `p5a9c3e7f1b4`, `q6b1d4f8a2c5`), then a calendar resync for connected businesses.
