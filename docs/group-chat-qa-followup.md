# Group Chat: answer to the consolidated QA requirements

For the frontend and mobile developers, QA, product and compliance. Paths start with `/api/v1`. The OpenAPI contract of all group chat endpoints is in `group-chat-openapi.json` (exported from this code); once deployed it is also in Swagger at `/docs` (tag "Group Chat"). The general contract stays in `group-chat-api.md`.

**Deployment.** Everything marked "built now" is in the repository only. It has **not been deployed**, and it has been tested on SQLite with fake identity, notification and socket services, **not** on PostgreSQL or staging. "Existed before" means it was already in the code; whether your environment runs it has not been checked.

Deploy: `alembic upgrade head` (new revision `e4b8d1f6a3c9`, after `d3f6a9c2e5b8`; it only adds columns and one table), then restart the API and socket processes.

## 1. Status of every item

| Item | Status | Short answer |
|---|---|---|
| #35 delete a group | **Needs product decision** | Not built. Close and archive are what exists |
| #28 / #44 which trainings allow a group | **Needs product decision** | Not enforced; behaviour unchanged |
| #79 duplicate names | **Built now** | 409 on create and rename |
| #93 after a training or event ends | **Needs product decision** | Nothing happens automatically today |
| #40 group display name | **Built now** | Stored and shown |
| #40 / #61 / #81 tell the inviter | **Built now** | Accept and decline |
| #40 / #81 sent invitations | **Built now** | `GET /groups/invitations/sent` |
| #42 history before joining | **Built now**, compliance to confirm | Off by default |
| #46 departed groups read-only | **Built now** | Also applies to people who already left |
| #75 / #123 withdrawn consent | **Listing built now; reading back needs compliance decision** | Read-back is switched off |
| #15 / #121 who reacted | **Built now** | `GET …/messages/{mid}/reactions` |
| #58 tell the author of a reaction | **Built now** | |
| #77 / #118 who read | **Built now** | `readers` on read-status |
| #111 actor notified on close / reopen | **Built now** (fix) | |
| #112 / #119 report notifications | **Built now** (fix), confirm on staging | The cause is likely but not proven |
| #45 filters | **Built now** | |
| #64 / #88 my reports | **Built now** | |
| #113 report description in audit | **Built now** | Compliance only |
| #71 / #114 names in audit | **Built now** | The member filter existed before |
| #87 grievance officer | **Needs ownership decision** | Server settings only |
| #97 data requests | **Existed before** | Automatic, no approval step |

## 2. What the apps must change

1. `GET /groups` **now also returns groups the person left** (`membership_status: "left"`). Show them as read-only, or pass `membership=active` for the old list.
2. A 403 no longer always means "remove the group from the list": someone who left can read but cannot post, mark read or list members. Use `permissions`.
3. `PATCH /groups/reports/{id}` now refuses some status changes (409).
4. Confirm the four deep-link routes (section 5).

Socket.IO events, listeners and transports are unchanged. The only difference is that `group_updated` may carry `history_visibility`; refetch the group when it does.

## 3. Item by item

### #35 Deleting a group: needs a decision

There is no group delete. `POST /groups/{id}/close` makes a group read-only; `PATCH /conversations/{id}/archive` removes it from one person's list. (`DELETE /conversations/{id}` is the direct-chat feature that hides a chat from one inbox; it is not group deletion.)

Proposal, if approved: soft delete only (nothing erased); the owner or the clinic's Enterprise Admin; only while nobody else has accepted, there is no message apart from system lines, no report and no legal hold; restore by compliance. Otherwise the answer is 409 and the group is closed instead.

### #28 / #44 Which trainings allow a group: needs a decision

Today `POST /groups` checks who you are and whether the training is yours to manage, **not its status or dates**. Please answer yes or no for Enterprise Admin and for Provider:

| Training | Enterprise Admin | Provider |
|---|---|---|
| Draft | | |
| Unpublished | | |
| Published, not started | | |
| Ongoing | | |
| Completed / ended | | |
| Cancelled / inactive | | |

Existing groups are not affected when a training changes. `GET /groups/trainings` already returns each training's `status` and accepts `status=` as a filter. `can_create_group` and a reason will be added with the rule. Event groups already enforce published or completed (409) and return `can_create_group` with `reason: "event_not_open"`.

### #79 Duplicate group names: built

Training and event groups only. Case and extra spaces are ignored; closed groups count. Create and rename answer:

```json
409 { "detail": { "code": "GROUP_NAME_DUPLICATE", "message": "A group with this name already exists for this training" } }
```

There is no database constraint, so two requests at the very same moment could both succeed.

### #93 After a training or event ends: needs a decision

Nothing closes or locks a group automatically. Please decide: automatic read-only, manual close, or stay open; who may reopen or extend; and what rescheduling, extension, cancellation and multiple sessions do.

### #40 Group display name: built

Set on `POST /groups/{id}/accept` (`display_name`) or later with `PATCH /groups/{id}/preferences` (`{"display_name": "enxoooo"}`; `""` removes it; an email address is 422).

| Where | Field with the chosen name | Account name |
|---|---|---|
| `GET /groups/{id}/members` | `name` (and `display_name`, null if none) | `account_name` |
| messages: list, send, pinned, search | `sender_name` | `sender_account_name` |
| read-status, reaction details | `display_name` | |
| group details | `my_display_name` (the caller's own) | |
| `GET /conversations` | `last_message.sender_name` | |

The account name is `null` where one patient looks at another in a program group. The audit trail keeps account names.

People who accepted **before** this deploy show their account name until they set a name through preferences. A member can choose a misleading name; providers still get `account_name`.

### #40 / #61 / #81 Inviter notifications: built

Only the person who invited, only while still in the group, and not if they muted it. One per answer. Categories `group_invitation_accepted` and `group_invitation_declined` (section 5). Withdrawing consent while still invited counts as a decline.

### Sent invitations: built

`GET /groups/invitations/sent?group_id=&status=&page=1&page_size=20`, status `pending | accepted | declined | withdrawn` (`withdrawn` = cancelled by an admin before an answer). The caller sees invitations **they** sent, in groups where they are still owner or admin. One row per person and group: inviting again replaces the earlier row.

```json
{ "items": [ { "group_id": "b6e8f3b3-…", "group_name": "Yoga batch Oct 2026", "group_status": "open",
    "recipient_id": "885168a7-…", "recipient_name": "Pri", "status": "accepted", "membership_status": "active",
    "invited_at": "2026-12-07T11:06:19.801447", "responded_at": "2026-12-07T11:06:19.825870", "withdrawn_at": null } ],
  "total": 3, "page": 1, "page_size": 20 }
```

### #42 History before joining: built

`PATCH /groups/{id}/settings`, owner or admin, open group:

```json
{ "history_visibility": "full_history", "reason": "new joiners need the plan" }
{ "history_visibility": "from_date", "history_visible_from": "2026-11-01T00:00:00Z" }
```

| Value | A member can read |
|---|---|
| `from_join_date` (default, as before) | from the day they joined |
| `full_history` | everything |
| `from_date` | from that date, or from joining if that is earlier |

- The same rule applies to messages, search, pins, files, attachment download and quoted replies. Removed and retracted messages still show only their placeholder. Cursor and paging are unchanged. Old messages do not count as unread.
- Invited and declined people read nothing.
- Care groups: 409 `HISTORY_VISIBILITY_NOT_ALLOWED` (they keep the per-person `share-history` with the patient's agreement). Future date: 422.
- A change applies **at once to every member**, including narrowing it again. It is written to the audit trail (`history_visibility_changed`) and announced in the group. The invitation text says what is shared, and that text is saved with the consent.
- Group details return `history_visibility`, `history_visible_from`, `permissions.can_change_history_visibility` and `permissions.can_read_history`.

**For compliance to confirm:** until now a program group never showed earlier history. Existing members are told by a system line but are **not** asked to consent again. If they must be, do not turn the setting on until that is built.

Also fixed: a member could fetch an attachment from before they joined, or from a removed message, if they knew its id.

### #46 Departed groups: built

`GET /groups?membership=all|active|left` (default `all`, current groups first; works with `q`, `page`, `kind` and the context filters). A departed group returns:

```json
{ "membership_status": "left", "consent_status": "granted", "left_at": "2026-12-07T11:06:19.987728", "withdrawn_at": null,
  "history_access": "read_only", "has_pending_invitation": false, "my_role": null, "unread_count": 0,
  "permissions": { "can_read_history": true, "can_post": false, "can_report": false, "can_withdraw_consent": true } }
```

(only the permissions that matter here are shown)

| A departed member can | cannot |
|---|---|
| read details, messages, search, pins, files and download attachments, **up to `left_at`** | post, react, mark read, mute or pin, report |
| withdraw consent | list members, see read information, who reacted, transcribe, join the socket room |

Messages are shown as they were when they left: later edits, reactions and pins are not included. They get no new messages or notifications. Coming back needs a new invitation and acceptance; the time away stays hidden unless the group shares history. There is no "request to rejoin".

- This applies **to people who left before the deploy** too.
- Someone **removed** by an admin reads nothing. An admin can end a departed member's history with `DELETE /groups/{id}/members/{user_id}` (audit `history_access_revoked`).

### #75 / #123 Withdrawn consent: listing built, reading back off

The withdrawn group stays in `GET /groups` with `membership_status: "left"`, `consent_status: "withdrawn"`, `withdrawn_at` and `history_access: "none"`. The name is shown; description and last message are not.

**Conflict to settle first:** the published rule is that withdrawing ends access at once. Reading earlier history afterwards is therefore built but **switched off** (`GROUP_WITHDRAWN_HISTORY_ENABLED=false`). If compliance approves it, set it to `true`: the person then gets the same read-only view as #46, cut off at the withdrawal time.

- Withdrawal changes both: membership becomes `left` and the consent record gets `withdrawn_at`.
- The audit entry `consent_withdrawn` has `details`: `withdrawn_at`, `consent_id`, `history_access`.
- `can_withdraw_consent` is true for a member (not the owner) and for someone who left and has not withdrawn.
- Rejoining needs a new invitation and fresh consent.

### #15 / #121 Who reacted: built

`GET /groups/{id}/messages/{mid}/reactions?emoji=&page=1&page_size=50`, active members. It changes nothing. 403 not a member, 404 message not visible to you, 409 message removed.

```json
{ "message_id": "14ea8161-…", "counts": { "👍": 1 },
  "items": [ { "user_id": "885168a7-…", "display_name": "Pri", "emoji": "👍", "reacted_at": "2026-12-07T11:06:19.911771" } ],
  "total": 1, "page": 1, "page_size": 50 }
```

### #58 Reaction notification: built

To the author, once per person, message and emoji. A different emoji notifies again; removing and re-adding does not. Nothing for your own message, a muted group or an author who has left. Category `group_reaction` (section 5).

### #77 / #118 Who read: built

`GET /groups/{id}/messages/{mid}/read-status` now has `readers`. As before, patients in a program group get 403.

```json
{ "message_id": "14ea8161-…", "seen_by_count": 1, "recipient_count": 2, "label": "seen by 1 of 2", "seen_by": ["885168a7-…"],
  "readers": [ { "user_id": "885168a7-…", "display_name": "Pri", "read_at": "2026-12-07T11:06:19.932121", "read_at_is_approximate": false } ] }
```

`read_at_is_approximate: true` means the time is when they last read the group, not when they first read this message. That is the case for reads from before the deploy and for reads made through `PATCH /conversations/{id}/read`.

### #111 Close and reopen: fixed

The person who closes or reopens is no longer notified. Everyone else still is.

### #112 / #119 Report notifications: fixed, please verify

The likely cause: admins are looked up with the **reporter's** token, which a patient or provider probably cannot use to list them. This could not be proven without the identity service. Now, if that lookup returns no Enterprise Admin, administrators of the clinic that this service has already seen acting as an admin are notified.

- Recipients are unchanged: the clinic's Enterprise Admins and the Platform Super Admins. **Please confirm.** The Super Admin has no group chat screen today.
- If a clinic's admin has never done anything in group chat and the lookup fails, nobody is notified; the server logs `group report … nobody could be notified`. Check `INVIGORATE_INTERNAL_API_KEY` on the server and file a test report on staging.
- The fallback can include a former admin. The notification carries the group name and report id, no report text; opening the report still checks the role.
- The same person reporting the same thing while it is open does not alert twice. The report is still saved.

### #45 Filters: built

`GET /groups?context_type=training|event&context_id=<uuid>` with the usual `q`, `page`, `page_size` and correct `total`. The drop-down options, over all of the caller's groups:

`GET /groups/context-options?membership=all&archived=false`
```json
{ "items": [ { "context_type": "training", "context_id": "1ed0e0d6-…", "context_name": "Yoga Basics", "group_count": 1 } ], "total": 1 }
```

### #64 / #88 My reports: built

| Call | Who |
|---|---|
| `GET /groups/reports/me?status=&page=&page_size=` | the reporter, own reports only |
| `GET /groups/reports/me/{report_id}` | the reporter (404 for anyone else) |
| `GET /groups/reports/{report_id}/history` | compliance: reviewer, time, internal note |
| `PATCH /groups/reports/{report_id}` | compliance: `status`, `note` (internal), `public_summary` (shown to the reporter) |

```json
{ "id": "000f7196-…", "group_id": "b6e8f3b3-…", "group_name": "Yoga batch Oct 2026", "report_type": "group", "message_id": null,
  "reason": "spam", "details": "this is the desc", "status": "resolved",
  "submitted_at": "2026-12-07T11:06:19.951926", "updated_at": "2026-12-07T11:06:19.965577",
  "resolution_summary": "The message was removed.",
  "history": [ { "status": "open", "at": "…" }, { "status": "reviewing", "at": "…" }, { "status": "resolved", "at": "…" } ] }
```

Without a `public_summary` the reporter gets a standard sentence. Reviewer notes and identity are never in these two reporter calls.

| From | To |
|---|---|
| open | reviewing, resolved, dismissed |
| reviewing | resolved, dismissed |
| resolved, dismissed | reviewing (reopen; `note` required) |

Errors: 409 `REPORT_TRANSITION_NOT_ALLOWED`, 422 `REPORT_NOTE_REQUIRED`. Resolving or dismissing **only changes the status**. Hiding a message, muting or removing a member and closing the group are separate calls. The reporter is notified on each change (`group_report_status`).

### #113 Report description in the audit trail: built

`GET /groups/{id}/audit` entries for reports now have `report_description`, filled in **for compliance only**; the group owner gets `null`.

**Existing behaviour, not changed, for compliance to review:** the group owner can read the audit trail, which shows who filed a report and the reviewer's internal note. So an owner can identify a reporter, including a report about the owner. Say if the owner should not see report entries.

### #71 / #114 Names in the audit trail: built

Every entry has `actor_name` and `target_user_name`, saved when it happens, so they remain after the person leaves. For entries from before the deploy the name is looked up when read and can be `null`. The affected-member filter `target_user_id=` already existed. New, for its drop-down: `GET /groups/{id}/audit/members` (owner, compliance):

```json
{ "items": [ { "user_id": "885168a7-…", "name": "Priya Sharma", "membership_status": "left" } ], "total": 1 }
```

### #87 Grievance officer: needs an ownership decision

`GET /groups/grievance-officer` returns `{ "configured", "name", "email", "phone" }` from the server settings `GROUP_GRIEVANCE_OFFICER_NAME`, `_EMAIL`, `_PHONE`. One officer for the whole platform. There is **no create or update API**, and reports are **not** sent or forwarded to the officer: it is contact information only. "Not configured" is fixed by setting those three values on the server (the client supplies them). Decide whether it should be per clinic and managed in the app.

### #97 Data requests: existed before

- Processed **automatically**. No review or approval, and no approver role. A worker in the API process checks every 30 seconds.
- `received` → `in_progress` → `completed` or `failed`. An error while building goes straight to `failed`. Only an interrupted job (15-minute lease) is picked up again, up to three times.
- Retry: `POST /groups/data-requests/{id}/retry`, owner of the request, only when `failed` (otherwise 409). `error_code`: `export_too_large` (10 MB limit), `generation_failed`, `processing_interrupted`.
- Download when `completed`: `GET /groups/data-requests/{id}/download`. 409 not completed, 410 expired or unavailable, 404 someone else's. Kept 7 days.
- Rely on `status`, `error_code`, `completed_at`, `expires_at`.

## 4. Permissions and errors added

| Call | Allowed | Errors |
|---|---|---|
| `GET /groups/invitations/sent` | signed in; own invitations where still owner or admin | |
| `GET /groups/context-options` | signed in; own groups | |
| `PATCH /groups/{id}/settings` | owner, admin | 403, 409 closed or care group, 422 |
| `GET /groups/{id}/messages/{mid}/reactions` | active member | 403, 404, 409 |
| `GET /groups/reports/me[/{id}]` | the reporter | 404 |
| `GET /groups/reports/{id}/history` | clinic Enterprise Admin, Super Admin | 403, 404 |
| `GET /groups/{id}/audit/members` | owner, compliance | 403 |

Coded errors have the shape `{"detail": {"code": "…", "message": "…"}}`; the others stay `{"detail": "…"}`.

## 5. Notifications

All use the existing feed (`GET /users/me/notifications`) and the existing `notification` event. `metadata` always has `category` and `conversation_id`. "Push in program groups" means program, training and event groups get push as well; care groups stay inside the app.

| Category | To | Extra metadata | Push |
|---|---|---|---|
| `group_invitation_accepted`, `group_invitation_declined` | the inviter | `group_name`, `member_user_id`, `member_name`, `action`, `responded_at` | in program groups |
| `group_reaction` | the message author | `group_name`, `message_id`, `actor_user_id`, `actor_name`, `emoji`, `message_preview` | in program groups |
| `group_report_status` | the reporter | `group_name`, `report_id`, `status` | in program groups |
| `group_report_filed` | Enterprise Admins, Super Admins | `group_name`, `report_id`, `about` (`message` or `group`) | no |

All four also have `entity_type`, `entity_id` and `deep_link`. `message_preview` is left out for care groups.

```json
{ "category": "group_invitation_declined", "conversation_id": "b6e8f3b3-…", "group_name": "Yoga batch Oct 2026",
  "member_user_id": "3ac88b45-…", "member_name": "Ravi Kumar", "action": "declined", "responded_at": "2026-12-07T11:06:19Z",
  "entity_type": "group", "entity_id": "b6e8f3b3-…", "deep_link": "/groups/b6e8f3b3-…" }
```

Deep links are **placeholders until the frontend confirms its routes**; each is a server setting:

| Setting | Default |
|---|---|
| `GROUP_LINK_GROUP` | `/groups/{group_id}` |
| `GROUP_LINK_MESSAGE` | `/groups/{group_id}?message={message_id}` |
| `GROUP_LINK_REPORT_REVIEW` | `/groups/reports?report={report_id}` |
| `GROUP_LINK_MY_REPORT` | `/groups/my-reports/{report_id}` |

## 6. Decisions waiting

1. #35: allow deleting a group, and on what conditions?
2. #28 / #44: the table in section 3.
3. #93: what happens when the activity ends?
4. #42: is a system line enough for existing members, or must they consent again?
5. #75 / #123: may a person read earlier history after withdrawing consent?
6. #112: are Enterprise Admin and Super Admin the right report recipients?
7. #113: may the group owner see report entries (reporter and reviewer note)?
8. #87: scope and owner of the grievance officer, and its contact details.
