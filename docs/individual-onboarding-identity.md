# Individual onboarding: identity, certification, documents, notifications

Base path `/api/v1/physicians` (used for every individual profession). Migration `n3e7c1a5d9f2`.

## What the frontend changes
1. **Documents:** `POST /documents` (multipart `file`, `kind` = `license` | `identity` | `personal_id` | `certificate`; PDF, JPEG or PNG, 10 MB) returns `{id,...}`.
   Send that id as `license_document_id`, `identity_document_id`, `personal_id_document_id` or `certificate_document_id` on `PUT /applications/me`.
   **Sending a `/api/v1/uploads/...` URL now returns 422 `DOCUMENT_UPLOAD_REQUIRED`** (set `PROVIDER_ALLOW_PUBLIC_DOCUMENT_URLS=true` while migrating).
2. **Viewing:** `GET /documents/{id}/link?download=false` (the applicant, or a Super Admin) returns `{url, expires_at}`; prefix `url` with the API address and open it.
   It works for 5 minutes without a token. `GET /documents/{id}/access-log` (Super Admin) lists uploads, links, views and downloads.
3. **Personal ID:** `GET /id-types?country=IN` returns `{required, id_types: [{code, label, pattern, example, requires_expiry, document_required}]}`.
   Patterns apply to the number upper-cased without spaces, dots or hyphens. Send `personal_id_type`, `personal_id_number`, `personal_id_expires_on`.
   Responses carry only `personal_id_number_masked`; never send that back as the number.
4. **LinkedIn:** optional `linkedin_url` (http/https on linkedin.com).
5. **Certification** (professions without a licence): `certification_name`, `issuing_organization`, `certification_issued_on`, `certification_expires_on` (optional),
   `certificate_document_id`. All but the expiry are required at submit.
6. **Queue:** `GET /applications?profession=coach`.

New error codes: `ID_ALREADY_REGISTERED` (409), `INVALID_ID_TYPE`, `INVALID_ID_NUMBER`, `ID_NUMBER_REQUIRED`, `COUNTRY_REQUIRED`, `DOCUMENT_NOT_FOUND`,
`DOCUMENT_UPLOAD_REQUIRED`, `UNSUPPORTED_DOCUMENT_TYPE`, `DOCUMENT_TOO_LARGE` (413), `ENCRYPTION_NOT_CONFIGURED` (503), `CERTIFICATION_EXPIRED` (409).

## Country configuration (Super Admin)
`PUT /countries/{country}` also takes `requires_personal_id` (default false) and `id_types`. With no `id_types` the built-in suggestions apply
(IN: PAN, passport, driving licence; US: SSN, EIN, ITIN, passport, driver's license; elsewhere: passport, national ID). These are input formats to be
confirmed by legal/compliance, not statements of law. Aadhaar is deliberately not offered. A matching format does not show a number is genuine.

## Approval
* Approval needs the reviewer's recorded checks (`POST /applications/{id}/verify`); `PROVIDER_APPROVAL_REQUIRES_VERIFICATION` is now on by default.
  Editing anything a check was about clears that check.
* Approval creates the one-person Enterprise in Marketplace. Enterprise Admin portal access comes from the identity service: see the next section.

## Enterprise Admin portal access
The applicant needs an organisation in the identity service with their account as **`tenant_owner`**. Identity chooses the organisation's id, so Marketplace
replaces its own `tenant_id` with Identity's (on every table that holds it) once it has checked the owner is the applicant.

`portal_access` on an application (also a filter on `GET /api/v1/physicians/applications`):

| value | meaning | what the frontend should show |
|---|---|---|
| `not_set_up` | approved, nothing has been done (provisioning off, or approved before this) | Super Admin: warn, offer Retry / Link |
| `pending` | being set up, retried automatically | applicant: "Access is being set up" |
| `invited` | organisation exists; membership waits for the first sign-in | applicant: "Accept the invitation if you got one, then sign in" |
| `active` | the applicant has a `tenant_owner` membership | applicant: the Enterprise Admin link (sign in again for a fresh token) |
| `failed` | gave up; `portal_access_error` says why (Super Admin only) | Super Admin: Retry or Link |

Super Admin endpoints (both return the application):
* `POST /api/v1/physicians/applications/{id}/portal-access` sets it up or retries. 409 `PORTAL_PROVISIONING_OFF`, `NOT_APPROVED`, `PORTAL_ACCESS_IN_PROGRESS`.
* `POST /api/v1/physicians/applications/{id}/portal-access/link` `{identity_tenant_id}` links an organisation made by hand. 409 `ALREADY_LINKED`;
  422 `PORTAL_LINK_FAILED` (the applicant is not its `tenant_owner`, or it is another business's); 502 the identity service could not be asked.

Automatic provisioning (`PROVIDER_PORTAL_PROVISIONING_ENABLED`, **default false**): approval marks `pending` and calls `POST /api/v1/internal/tenants`
with the applicant's sign-in e-mail (never the e-mail typed on the application) and the slug `provider-<application id>`, which is looked up first so a retry
cannot make a second organisation. The `portal_access` job retries after 5, 10, 20, 40, 80 minutes; after `PROVIDER_PORTAL_MAX_ATTEMPTS` (6) it is `failed`
and Super Admins are notified. It also re-checks `invited` hourly. The job needs `PAYMENT_JOBS_ENABLED` (on by default in production) and has no signed-in token.

Manual route while it is off: a platform Super Admin creates the organisation in the identity service with the applicant's sign-in e-mail as owner, then
calls `.../portal-access/link` with its id. Linking only reads from Identity (it needs `INVIGORATE_INTERNAL_API_KEY` and/or the Super Admin's token).

**Confirm with the identity team before switching it on** (read from their published API, never called for real):
1. What happens when `ownerEmail` already has an account (every applicant has one)? Is the same user id made owner? Try a throwaway account first.
2. Which credentials do `/api/v1/internal/*` calls need? If a Bearer token is required, the background retries cannot work and a Super Admin must press Retry.
3. Are `module=enterprise`, `industryType=healthcare`, `companySize=1-10`, `plan=starter` accepted and right (`PROVIDER_IDENTITY_*`)?
4. Is a `pending` membership listed by `GET /api/v1/internal/tenants/{id}/users`, and does it become `active` at first sign-in?

Not covered: suspending a provider does not deactivate their organisation in Identity.

## Notifications
In-app, push and e-mail to the applicant on submitted, changes requested, approved, rejected, suspended, reinstated; in-app and push to Super Admins on each
submission. No ID, licence number, document link or reviewer note is in any message. Expiry reminders (registration, certification, ID) go 30 and 7 days
before, from the `provider_expiry` scheduled job (needs `PAYMENT_JOBS_ENABLED`; a Super Admin can run `POST /finance/jobs/run`).
Deep links: `PROVIDER_DEEP_LINK_APPLICANT`, `PROVIDER_DEEP_LINK_SUPER_ADMIN` (set them to the real frontend routes).

## Settings before deploying
Run `alembic upgrade head` (`r7c2e5a9b3d6` adds the portal access columns).

| setting | note |
|---|---|
| `KYC_ENCRYPTION_KEY` | required in production (long random value, in the secret store). Losing it loses the stored IDs and documents |
| `KYC_HASH_KEY` | optional; duplicate detection. Never change it once IDs are stored |
| `KYC_KEY_PROVIDER` | `local` (above) or `vault` (the managed Vault Transit key used for payment fields) |
| `UPLOAD_DIR` | must be a persistent volume; private documents live in `UPLOAD_DIR/private` |

## Not covered
* **Documents already uploaded** through `POST /uploads/` stay readable by anyone who has the URL (that download route has no sign-in). They need moving.
* Cloud KMS, AI document checks, registry / WES verification, LinkedIn summaries and the applicant verification charge are not built.
* No endpoint reveals a full ID number; the reviewer reads it from the document.
