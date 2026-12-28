# Configurable onboarding forms for individual providers

For the web, mobile and Platform Admin developers. A Super Admin builds the form; the applicant fills in the resolved version; the application stays tied to
that version. Enterprise onboarding forms on the same routes work as before.

All paths start with `/api/v1`.

**Deploy:** run `alembic upgrade head` (revision `v2c7e4a9d1f3`). Until a form is published, onboarding behaves exactly as before.

## 1. Sign-in changes on `/onboarding-forms` (applies to enterprise forms too)

| Route | Who |
|---|---|
| Any create, update, publish, unpublish, duplicate, delete | Super Admin (401 without a token, 403 otherwise). **Before, these needed no token at all** |
| `GET` of enterprise forms | open, as before |
| `GET` of individual forms (list, detail, versions, audit, assignments) | Super Admin. Others get 404, and individual forms are left out of the list |

## 2. Building a form (Super Admin)

| Method and path | What it does |
|---|---|
| `GET /onboarding-forms/field-types` | the field types, their value types, validation rules and upload types |
| `GET /onboarding-forms/core-fields` | the built-in `core_key`s and the application property each is stored in |
| `POST /onboarding-forms/` | create (`registration_type: "individual"`) |
| `GET /onboarding-forms/?registration_type=individual&scope=&status=` | list; `status` also takes `active` / `inactive` |
| `GET /onboarding-forms/{id}` | detail with `draft_version`, `published_version`, `assignment` |
| `PUT /onboarding-forms/{id}` | save the draft. `sections` / `assignment` left out are kept |
| `PUT /onboarding-forms/{id}/publish` | freeze the draft as the next version and offer it |
| `PUT /onboarding-forms/{id}/deactivate` (or `/unpublish`), `/activate` | stop or resume offering it |
| `PUT /onboarding-forms/{id}/retire`, `/restore` | withdraw, bring back (not active) |
| `DELETE /onboarding-forms/{id}` | archive. Applications filled with it can still be read |
| `POST /onboarding-forms/{id}/duplicate` | `{"name": "..."}` |
| `GET` / `PUT /onboarding-forms/{id}/assignments` | selective forms |
| `GET /onboarding-forms/{id}/versions`, `/versions/{version_id}` | history |
| `GET /onboarding-forms/{id}/audit` | who did what, with before and after |

### Body

```json
{
  "name": "Physicians in India",
  "registration_type": "individual",
  "scope": "selective",
  "status": "draft",
  "assignment": { "profession_codes": ["physician"], "country_codes": ["IN"], "specialty_codes": [], "domain_codes": [], "pillar_codes": [] },
  "sections": [
    { "stable_key": "about", "label": "About you", "position": 1, "fields": [
      { "source": "core", "core_key": "full_name", "required": true, "position": 1 },
      { "source": "core", "core_key": "domain", "renderer": "dropdown", "options": [{ "value": "fitness", "label": "Fitness", "position": 1 }] },
      { "source": "custom", "stable_key": "has_clinic", "label": "Do you run a clinic?", "renderer": "radio",
        "options": [{ "value": "yes", "label": "Yes" }, { "value": "no", "label": "No" }] },
      { "source": "custom", "stable_key": "clinic_photos", "label": "Clinic photos", "renderer": "image", "required": true,
        "validation": { "min": 1, "max": 5 },
        "composite_config": { "frontend_settings": {
          "visibility": { "field_key": "has_clinic", "operator": "equals", "value": "yes" },
          "upload": { "allowed_mime_types": ["image/jpeg", "image/png"], "max_file_size_mb": 5 },
          "content_visibility": "published", "tooltip": "Front and reception", "step": 2 } } }
    ] }
  ]
}
```

`PUT` must also send `registration_type: "individual"` and `name`; `description` and `enterprise_type` are replaced by what you send. `id` of a field stays the same across versions.

### Status

| Field | Values |
|---|---|
| `status` | `draft`, `in_review`, `published`, `retired`, `archived` |
| `is_active` | true when a published form is offered |
| `lifecycle` | `draft`, `in_review`, `active`, `inactive`, `retired`, `archived` (the same words as the other form builders) |
| `current_version` | latest published version number, 0 before the first publish |

`status` is never `active` or `inactive`; read `lifecycle` or `is_active` for that. Editing a published form changes only the draft
(`has_unpublished_changes`); applicants keep seeing the published version until you publish again.

### Field types

| `renderer` (aliases accepted) | `value_type` / what the applicant sends | `validation` |
|---|---|---|
| `text` | string | `min_length`, `max_length`, `pattern` |
| `rich_text` | string (HTML, cleaned on save) | `min_length`, `max_length` |
| `textarea` | string | `min_length`, `max_length`, `pattern` |
| `dropdown` (`select`), `radio` | one option value | |
| `checkbox`, `multiselect` | string[]; a `checkbox` without options is a boolean | `min`, `max` (how many) |
| `number` | number | `min`, `max` |
| `date` | `YYYY-MM-DD` | |
| `time` | `HH:MM` | |
| `url` | string | |
| `image` (`media_upload`) | document ids | `min`, `max` (files, default max 10) |
| `file` (`file_upload`) | document ids | `min`, `max` (files, default max 10) |
| `video` | document ids | `min`, `max` (files, default max 3) |
| `tags` | string[] | `min`, `max` (tags), `max_length` (per tag) |

`pattern` is searched anywhere in the value: anchor it with `^` and `$` for a full match.

### Assignment and which form wins

Selective forms need `profession_codes`; the other lists narrow it. First match wins:

1. active selective form for profession and country (more restrictions win: specialty, domain, pillar)
2. active selective form for the profession with no country restriction
3. the active global form
4. no form: the built-in provider fields

Only one form can be active for the same applicants: publishing or activating a second one is 409 `ASSIGNMENT_CONFLICT` with `conflicting_configuration_id`.
Deactivate the old one first.

### What a form cannot switch off

The profession and country registration rules still apply: licence number and authority, licence and identity documents, personal ID, certification. If the form
leaves one out, hides it or makes it optional, the applicant's copy of the form adds it (`system_required`, `system_added`, `platform_required`) and submit asks for it.
`full_name`, `email`, `country` and `profession` cannot be hidden, conditional or admin only. `phone`, `specialty` and `qualification` are up to the form once one is published.

## 3. Filling the form in (applicant)

```
GET /physicians/form-configuration/active?profession=physician&country=IN&specialty=&domain=&pillar=
```

Returns `source` (`published` | `default`), `configuration_id`, `version_id` = `form_configuration_version_id`, `version`, `sections[]`, `platform_required[]`.
Disabled and `admin_only` fields are left out. Country-specific `extra` fields and ID types still come from `/physicians/countries` and `/physicians/id-types`.

**Fetch it again whenever profession, country, specialty, domain or pillar changes**: a different form may apply.

### Save and submit

`PUT /physicians/applications/me` (all fields optional):

```json
{
  "country": "IN", "full_name": "Dr Meera Rao", "domain": "fitness",
  "form_configuration_version_id": "b1f0…",
  "custom_values": [ { "field_id": "6f1c…", "stable_key": "has_clinic", "value": "yes" },
                     { "field_id": "9a2e…", "stable_key": "clinic_photos", "value": ["<document id>"] } ]
}
```

- Built-in fields are sent as their own properties (`license_number` is `registration_number`; documents are `*_document_id`). `custom_values` is only for custom fields.
- `custom_values` is an **array** and replaces the saved set. `field_id` or `stable_key` is enough.
- A draft keeps part-filled values; only the shape is checked (422 `INVALID_CUSTOM_VALUE` with `errors[]`).
- 409 `FORM_VERSION_OUTDATED` / `FORM_VERSION_MISMATCH`: fetch the active form again (`expected_version_id` is included).

`POST /physicians/applications/me/submit` answers 422 `APPLICATION_INCOMPLETE` with `errors[]` = `{field, message}`; custom fields are
`custom.<stable_key>` and form errors also carry `code` and `field_id`. The same list is `missing` on every application response.

- Fields hidden by `visibility` are not required, and their answers are dropped at submit.
- A published form applies even when the client sends no version id.
- A draft stays on the version it was started with while the same form applies. A submitted application never moves.

`GET /physicians/applications/me` and `/physicians/applications/{id}` return `form_configuration_id`, `form_configuration_version_id`, `custom_values[]`,
`domain`, `pillar`, and the uploaded files in `documents[]`.

```
GET /physicians/applications/{application_id}/form-configuration
```

The version exactly as published, for review and locked screens. Super Admin gets everything; the applicant gets it without `admin_only` fields.

## 4. Uploads for custom fields

`POST /physicians/documents` (multipart): `file`, `kind=custom`, `form_configuration_version_id`, `field_id` (id or `stable_key`). Put the returned `id` in the
field's value.

| Field | Default types | Also allowed if listed | Platform size limit |
|---|---|---|---|
| `image` | JPEG, PNG, WEBP, GIF | | 10 MB (`PROVIDER_DOCUMENT_MAX_MB`) |
| `file` | PDF, JPEG, PNG | DOCX, XLSX, PPTX, plain text | 10 MB |
| `video` | MP4, WEBM, QuickTime | | 100 MB (`PROVIDER_VIDEO_MAX_MB`) |

Type is decided by the file's content. Files are encrypted on disk, scanned when ClamAV is set up, and read only through
`GET /physicians/documents/{id}/link` (valid 5 minutes, logged). The content route supports byte ranges for video. 40 uploads per account.
The built-in licence, identity, ID and certificate documents are unchanged (PDF, JPEG, PNG).

Server setup to check before using video: the reverse proxy must allow request bodies of 100 MB, and with `KYC_KEY_PROVIDER=vault` the Vault request size limit
(32 MB by default) rejects large files.

## 5. Domain, pillar, specialty

There are no lookup tables or endpoints for these. The Super Admin types the options on the form's `domain`, `pillar` and `specialty` fields, and the applicant
sends the chosen option `value`. Assignment `domain_codes` / `pillar_codes` / `specialty_codes` are matched against those values (ignoring case).

## 6. Not included

- No endpoint for a Super Admin to fill in `admin_only` fields.
- No publish approval step: `in_review` is a label, and a Super Admin can publish a draft directly.
- `date` and `time` fields have no earliest / latest rule.
- Individual forms saved by the earlier builder open as drafts and must be published once.
