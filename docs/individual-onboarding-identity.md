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
* **Approval does not grant Enterprise Admin portal access.** It creates the one-person Enterprise and links the user's tenant in Marketplace. The user's
  role comes from the identity service, which must give approved providers the Enterprise Admin (tenant owner) role.

## Notifications
In-app, push and e-mail to the applicant on submitted, changes requested, approved, rejected, suspended, reinstated; in-app and push to Super Admins on each
submission. No ID, licence number, document link or reviewer note is in any message. Expiry reminders (registration, certification, ID) go 30 and 7 days
before, from the `provider_expiry` scheduled job (needs `PAYMENT_JOBS_ENABLED`; a Super Admin can run `POST /finance/jobs/run`).
Deep links: `PROVIDER_DEEP_LINK_APPLICANT`, `PROVIDER_DEEP_LINK_SUPER_ADMIN` (set them to the real frontend routes).

## Settings before deploying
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
