# Individual providers: moderation checks, notifications and audit trail (2026-12-22)

For the admin web app and whoever deploys. Paths start with `/api/v1/physicians`.

Deploy: **run `alembic upgrade heads` first** (migration `t9e4a7c2d5b1`, table `provider_notification_attempts`).

## Approval and reinstatement

- Approval repeats the duplicate checks on licence number and Personal ID (409 `LICENSE_ALREADY_REGISTERED`, `ID_ALREADY_REGISTERED`). The database
  already refused duplicates through unique indexes; this is a second check.
- Reinstatement is refused when the registration, certification **or Personal ID** has expired (409 `PERSONAL_ID_EXPIRED` is new).

## A reason the applicant receives

`request-changes`, `reject` and `suspend` take an optional `notification_reason` (3 to 300 characters) beside `reason`.

- `reason` is unchanged: shown to the applicant inside the application, never sent.
- `notification_reason` is added to the e-mail and push message. 422 `UNSAFE_NOTIFICATION_REASON` if it holds the applicant's licence or ID number,
  five or more digits in a row (dates written `YYYY-MM-DD` are fine), a link, an e-mail address or a record id. Nothing changes when refused.
  The screen is a safety net, not a guarantee: the reviewer should not type personal details.

## Who is told

| Event | Provider | Platform Admins |
| --- | --- | --- |
| New or resubmitted application | in-app, push, e-mail | in-app, push, **e-mail (new)** |
| Changes requested, approved, rejected, suspended, reinstated | in-app, push, e-mail | |
| 30 and 7 days before an expiry | in-app, push, e-mail | **in-app, push, e-mail (new)** |
| Portal access invited, then **again when active (new)** | in-app, push, e-mail | |

Platform Admins are the identity directory's Super Admins, the approving reviewer (in-app and push), and the addresses in
`PROVIDER_ADMIN_ALERT_EMAILS`. **Set that variable**: the scheduled job has no signed-in token, so the directory lookup may return nobody.

No message contains a link to the Enterprise Admin app. "Your access is ready" is sent only once `portal_access` is `active`.

## Delivery records and retries

Each attempt on each channel is one row: actor, event type, recipient, attempt number, result (`sent`, `failed`, `skipped`), error and the message.
A failed e-mail is retried by the `provider_expiry` finance job after 5, 10, 20, 40 minutes, up to `PROVIDER_EMAIL_MAX_ATTEMPTS` (5).
`skipped` means no SMTP account is configured and is not retried. In-app and push are recorded but not retried. `sent` means the mail server or push
service accepted it, not that it was read.

## Audit trail

`GET /applications/{id}/audit?source=&page=&page_size=` (Super Admin). Newest first. `source` is `application` (saves, submits, verification and
moderation decisions, portal access), `document` (upload, link issued, view, download, AI review), `payment` (verification-fee gateway events) or
`notification`. Each entry has `at`, `source`, `action`, `actor_id`, `actor_role`, `reason`, `details`.

The API only adds to these records and offers no way to change them. The database does not enforce that: if "immutable" must hold against someone
with database access, it needs database permissions or an external log. Notification records start at this deployment.

## Not done: these need a decision

1. **What expiry does.** Today an approved provider whose registration, certification or ID has expired stays approved, listed and bookable; only
   reminders and the reinstatement block apply. Options: hide from the directory and refuse new bookings; suspend automatically; or leave as is. Also
   what happens to bookings already made.
2. **Country ID approval checkpoint.** There is no separate one. The Personal ID is part of the identity check: approval (with
   `PROVIDER_APPROVAL_REQUIRES_VERIFICATION`) needs `identity_verified`, and changing the ID clears it. Say if a separate tick is expected.
3. **WES / accreditation registries.** No integration. A reviewer records the outcome by hand (`credential-check`, `PROVIDER_CREDENTIAL_PROVIDER=manual`).
   An automated one needs a chosen service, a contract and credentials.
