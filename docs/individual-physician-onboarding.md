# Individual physician onboarding and free consultations

Status: implemented on branch `shree`, tested on SQLite only. Not deployed. **Needs `alembic upgrade heads`** (migration `d3f6a9c2e5b8`: new tables
`physician_country_rules`, `physician_applications`, `physician_application_events`, plus `services.is_consultation` and
`service_bookings.free_consultation` / `free_consultation_number`; nothing existing changes).

## How it fits

A physician is **not** an Enterprise until a **Super Admin approves** the application. Approval creates a **one-person Enterprise**
(`business_category: "individual_practitioner"`, status `approved`, its own `tenant_id`). Services, bookings, payments, invoices, settlements and the
calendar then work as they do for any business. The licence is **reviewed by a person**: nothing is checked against a registry.

```
draft --submit--> submitted --approve--> approved <--suspend / reinstate--> suspended
                     |  \--request-changes--> changes_requested --submit--> submitted
                     \--reject--> rejected  (the physician may start a new application)
```

## 1. Country registration rules (Super Admin configures)

The form asks for what the country's rule says. **No country is pre-loaded**: the platform makes no claim about any country's requirements. Until a
Super Admin saves a rule, that country answers `422 COUNTRY_NOT_SUPPORTED`.

| Endpoint | Who | |
|---|---|---|
| `GET /api/v1/physicians/countries` | any signed-in user | active countries and what each asks for (build the form from it). `?include_inactive=true` is Super Admin only |
| `PUT /api/v1/physicians/countries/{ISO2}` | Super Admin | create or change a rule |

A rule: `country_name`, `authority_label` (what to call the issuing body), `number_label`, optional `number_pattern` (a regular expression the whole number must match),
`requires_expiry`, `requires_license_document`, `requires_identity_document`, `extra_fields` (`[{key, label, required}]`), `active`.

## 2. The physician's application

| Endpoint | |
|---|---|
| `GET /api/v1/physicians/applications/me` | my application, with `status`, `can_edit`, `can_submit`, **`missing`** (`[{field, message}]` a submit would refuse), `review_note`, `history`. 404 `NO_APPLICATION` before I start |
| `PUT /api/v1/physicians/applications/me` | save a draft (every field optional, so it can be saved part-way). Also how I fix an application the reviewer sent back |
| `POST /api/v1/physicians/applications/me/submit` | send it for review. 422 `APPLICATION_INCOMPLETE` with `errors: [{field, message}]` |

Fields: `country`, `full_name`, `email`, `phone`, `specialty`, `qualification`, `years_experience`, `bio`, `registration_authority`, `registration_number`,
`registration_issued_on`, `registration_expires_on`, `license_document_url`, `identity_document_url`, `extra` (the country's extra fields by key).

- **Documents**: upload with `POST /api/v1/uploads/` and send the returned `url`. Any other address is refused (`DOCUMENT_NOT_UPLOADED`).
- **Checked on submit**: all of the above that the rule requires; the number matches the country's pattern; the registration has not expired; dates are sane.
- **One licence, once**: the same number (ignoring spaces, dashes and case) cannot be on two live applications: 409 `LICENSE_ALREADY_REGISTERED`. A rejected application frees it.
- **One live application per user.** After a rejection the physician starts a new one with `PUT .../me`.
- A submitted application cannot be edited (409 `APPLICATION_NOT_EDITABLE`).
- The licence number and documents are visible to the applicant and the Super Admin only.

## 3. Super Admin review

| Endpoint | |
|---|---|
| `GET /api/v1/physicians/applications?status=&country=&q=&page=&page_size=` | the queue (drafts are not shown) |
| `GET /api/v1/physicians/applications/{id}` | one application with its full history |
| `POST .../{id}/approve` `{note?}` | creates the Enterprise and tenant. Re-checks the rules first (a licence that expired while waiting, 409 `APPLICATION_NO_LONGER_VALID`; a business email already used, 409 `BUSINESS_EMAIL_IN_USE`) |
| `POST .../{id}/request-changes` `{reason}` | back to the physician with a reason |
| `POST .../{id}/reject` `{reason}` | final for this application |
| `POST .../{id}/suspend` `{reason}` | the physician's Enterprise becomes `inactive`: **no new bookings** (409 `PHYSICIAN_NOT_ACCEPTING_BOOKINGS`). Existing bookings are untouched |
| `POST .../{id}/reinstate` `{note?}` | refused if the registration has expired (409 `LICENSE_EXPIRED`) |

Every step is written to the application's `history` (who, when, why).

## 4. After approval: the physician's own session

The identity service does not know the new business. So that the physician's requests resolve to their own tenant, the backend maps an **approved or suspended**
physician's user id to their tenant (`tenant_for_user`, used by `resolve_auth_tenant_id_with_db`). **What it cannot do is change the user's role.** To create
services or see their bookings the physician needs the Enterprise Admin role from the identity service: see "Enterprise Admin portal access" in
`individual-onboarding-identity.md`.

## 5. Free consultations, then paid

- A service marked **`is_consultation: true`** (new field on `POST/PUT /api/v1/services`) belonging to an **individual physician** gives each patient their
  **first N consultations with that physician free**. After that the normal price and payment apply.
- **N** is a platform setting: `GET /api/v1/physicians/consultation-policy` (anyone signed in), `PUT` (Super Admin, 0 to 2). **Provisional default: 1.** Finance / the business confirms.
- It is counted **per patient and per physician**, from the bookings themselves (never a stored counter). A booking uses one while it is anything but `cancelled` or `expired`,
  so **cancelling gives the free one back**. A `no_show` keeps it used.
- A free booking is created `confirmed`, `amount: 0`, `payment_status: not_required`, with **`free_consultation: true`** and `free_consultation_number` (1, 2) on the booking. No payment is taken.
- The patient is identified by user id, or by email (any case) for a booking the clinic makes for someone without an account.
- `GET /api/v1/physicians/consultation-allowance?service_id=` tells the app **before booking** `{applies, free_allowance, used, remaining, next_is_free, price, price_to_pay}` so it can show "Free".
- Two bookings at once cannot both take the last free one (the physician's row is locked while the booking is made).

## Open items (need a decision or another system)

1. **Role for an approved physician.** Built but switched off until the identity team confirms how it behaves: see "Enterprise Admin portal access" in `individual-onboarding-identity.md`.
2. **Countries and what each requires** are the business's to supply (no real regulatory data is loaded). Super Admin saves them with `PUT /physicians/countries/{code}`.
3. **Default and range of free consultations** (provisional 1, allowed 0 to 2) and **who pays for a free one** (today the physician simply earns nothing for it; any platform compensation is a Finance decision).
4. **No-show** currently uses up the free consultation. Confirm.
5. **Notifications** to the physician on approve / reject / changes requested are not sent yet. They can read `GET /applications/me`.
6. **Document privacy**: uploads are stored like other uploads. If licence documents must be access-controlled or encrypted at rest, that is a separate piece of work.
7. **Existing enterprise-admin approval** is a separate flow and is unchanged.

## 6. Other professions, identity (KYC) checks and the public directory

The same application, review and approval now serve every individual provider: physicians, psychologists, physiotherapists, dietitians, nutritionists, coaches, fitness trainers and other healthcare professionals. (The URLs keep the name `physicians`.) Run `alembic upgrade head` (`j9a3e6c1f5b8`).

**Profession.** `GET /api/v1/physicians/professions` lists them (`code`, `label`, `requires_credentials`); the application takes `profession` (default `physician`; 422 `PROFESSION_NOT_SUPPORTED`). A Super Admin changes or adds one with `PUT /professions/{code}`.
- `requires_credentials: true` (physician, psychologist, physiotherapist, dietitian, other healthcare): exactly as in sections 1 and 2.
- `requires_credentials: false` (nutritionist, coach, fitness trainer): no registration number, issuing authority, certificate, expiry or country extra fields are asked for, and an **identity document is always required** instead. Specialty and qualification (a certification) are still asked. A Super Admin can flip a profession either way (for example make nutritionists require a licence in a country that regulates them).
- The built-in `requires_credentials` values are starting points, **not a statement of any country's rules**: confirm them with the business and legal before launch.

**Identity (KYC) and credential checks.** `POST /applications/{id}/verify` `{identity_verified?, credentials_verified?, note?}` (Super Admin, application under review) records that a person checked the identity document and the registration or certificate; it appears in the history and as `identity_verified` / `credentials_verified` on the application. With `PROVIDER_APPROVAL_REQUIRES_VERIFICATION=true`, approval is refused (409 `VERIFICATION_REQUIRED`) until the checks that apply are ticked. It is off by default so existing flows are unchanged; **recommended on for launch**. Nothing is checked against an outside registry or a KYC vendor: that is a separate decision.

**Public directory (the customer app's coaching section).** No sign-in needed.
- `GET /api/v1/physicians/directory?profession=&country=&q=&min_rating=&page=&page_size=`: approved, not suspended, with at least one active service. A card has name, profession, specialty, qualification, years of experience, bio, country, `verified`, average rating and review count (approved service reviews), service count and the lowest price per currency.
- `GET /api/v1/physicians/directory/{enterprise_id}`: the card plus the active services (id, name, price, currency, duration, delivery modes). Book with `POST /api/v1/service-bookings`; the consultation price, tax and payment follow the normal booking flow.
- It never shows the licence number, documents, email or phone. A suspended provider disappears at once.
- Free consultations (section 5) apply to every individual provider's services, whatever the profession: tell me if coaches should be excluded.
