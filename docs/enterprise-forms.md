# Configurable Enterprise setup forms

Super Admin designs Enterprise forms, gives each approved tenant one, and the tenant owner sets up the Enterprise from it. Built on the same form builder as
Event and Training. No Auth change: the Invigorate authentication and tenant approval APIs are used as they are.

Swagger contract: [enterprise-forms.openapi.json](enterprise-forms.openapi.json). All paths are under `/api/v1/enterprises`.

## Flow

1. Super Admin creates a form, edits it, publishes it and activates it. A default form (business name, legal name, business email, base currency) exists from the start.
2. Admin web approves the tenant (Invigorate, unchanged), then calls `PUT /form-assignments/{tenantId}` with `data.tenant.id` of the approval answer.
3. Tenant owner signs in. `GET /me` says where they stand. The setup screen is drawn from `GET /me/setup-form` and submitted with `POST /me/setup-form`.
4. Later, details are viewed and edited with `GET` / `PATCH /{enterpriseId}/form-details`.

Approval and assignment are two separate calls. If the second one fails, retry it: it is safe to repeat.

## APIs

### Form management (Super Admin)

| Method and path | What it does |
|---|---|
| `GET /form-configuration/admin/field-registry` | Built-in fields |
| `GET`, `POST /form-configuration/admin` | List, create |
| `GET`, `PUT`, `DELETE /form-configuration/admin/{id}` | Read, edit the draft, delete (never published only) |
| `POST /form-configuration/admin/{id}/publish` `activate` `deactivate` `retire` | Lifecycle |
| `GET /form-configuration/admin/{id}/versions`, `/versions/{versionId}`, `/audit` | Versions and audit history |
| `.../admin/{id}/common`, `/common/sections...`, `/common/fields...`, `/common/review`, `/common/submit` | The section and field builder, identical to Event and Training |

Field types: `short_text` (rules `format: email|phone`, `min_length`, `max_length`, `pattern`), `rich_text`, `long_text`, `dropdown`, `radio`, `checkbox`, `number`,
`date`, `time`, `datetime`, `toggle`, `reference_url`, `tags`, `additional_images`, `supporting_document`, `video`. Conditional visibility works as on Training
(`composite_config.frontend_settings.visibility`).

Mandatory core fields: `business_short_name`, `business_legal_name`, `business_email`. They cannot be removed, hidden or made optional. The other built-in fields
(category, description, phone, website, contacts, addresses, logo, banner, brand colour, tagline, registration number, year founded, base currency) can be
switched off per form; they are saved on the Enterprise record. Everything else is a custom field.

A form created without `sections` starts with every standard field switched on and only the three mandatory ones required. The built-in default form keeps the
basic four. Value formats, rules per type and upload limits: [calendar-meetings-forms-answers.md](calendar-meetings-forms-answers.md#5-enterprise-configurable-forms).

A published version never changes. Editing a published form starts a new draft.

### Assignment and pending assignments (Super Admin)

| Method and path | What it does |
|---|---|
| `PUT /form-assignments/{tenantId}` | Assign or reassign. Body: `{"form": "default"}`, `{"form": "basic"}` or `{"configuration_id": "..."}`; optional `business_name`, `contact_email`, `use_latest_version` |
| `GET /form-assignments?status=awaiting_assignment` | Pending list, oldest first (also `assigned`, `completed`) |
| `GET /form-assignments/{tenantId}` | One tenant, with its assignment history |
| `POST /form-assignments/basic` | `{"tenant_ids": [...]}`: keep the basic form for tenants approved earlier |

* `default` is the active global form. `basic` is the four fields setup asked before, without a configurable form.
* The version is fixed when assigned. Repeating the same call keeps it; `use_latest_version: true` moves it.
* Reassignment is allowed until setup is completed, then 409 `SETUP_ALREADY_COMPLETED`.
* A tenant appears in the pending list after its owner or staff has opened setup. A tenant that was approved but never signed in is not known to Marketplace.
* Marketplace does not check the tenant ID with Auth. A wrong ID creates a row that no one uses; assign again with the right one.

### Setup (tenant owner)

`GET /me` states: `ready`, `setup_required`, `awaiting_form_assignment` (new), `tenant_not_active`, `multiple`, `deactivated`. While `setup_required`, `form_type` is
`basic` (the old `POST /me/setup` still works) or `form` (use `/me/setup-form`; the old one answers 409 `ASSIGNED_FORM_REQUIRED`). The setup-form APIs work for both.

`GET /me/setup-form` (trimmed to three fields):

```json
{"state": "setup_required", "setup_allowed": true, "reason": null, "enterprise_id": null,
 "form": {"configuration_id": "3edc9daf-…", "version_id": "40529122-…", "version": 1, "name": "Clinic onboarding", "status": "published", "is_active": true},
 "definition": {"sections": [{"id": "section_business", "key": "business", "title": "Business details", "order": 1, "fields": [
   {"key": "business_email", "label": "Business email", "type": "short_text", "renderer": "text_input", "required": true,
    "validation": {"max_length": 255, "format": "email"}, "options": [], "protected": true},
   {"key": "licence_number", "label": "Licence number", "type": "short_text", "renderer": "text_input", "required": true, "validation": {"max_length": 12}, "options": []},
   {"key": "clinic_kind", "label": "Kind of clinic", "type": "dropdown", "renderer": "select", "required": false,
    "options": [{"value": "dental", "label": "Dental"}, {"value": "physio", "label": "Physiotherapy"}]}]}]},
 "prefill": {"business_short_name": "Tester Shop", "business_legal_name": "Tester Shop", "business_email": "owner@example.test"}}
```

`POST /me/setup-form` (201 created, 200 `created: false` on a retry):

```json
{"version_id": "40529122-…", "values": {"business_short_name": "Tester Shop", "business_legal_name": "Tester Shop Pvt Ltd",
  "business_email": "owner@testershop.com", "licence_number": "KA-1234", "clinic_kind": "dental"}}
```

Validation failure (422):

```json
{"detail": {"code": "INVALID_VALUES", "message": "Licence number is required", "errors": [{"field": "licence_number", "code": "REQUIRED", "message": "Licence number is required"}]}}
```

`version_id` is `form.version_id` (null for the basic form). If the Super Admin reassigned in the meantime: 409 `FORM_VERSION_MISMATCH`, load the form again.

### Details and editing

| Method and path | What it does |
|---|---|
| `GET /{enterpriseId}/form-details` | `definition` of the saved version and `values` for every field on it |
| `PATCH /{enterpriseId}/form-details` | `{"values": {...}}`: only the fields sent change; `null` clears one |
| `GET /{enterpriseId}/form-details/history` | Setup and edits, with who, when, before and after |

Editing uses the version saved at setup, also after that form is changed, deactivated or retired. An Enterprise without an assigned form (existing ones) shows the
built-in fields.

## Permissions

| Action | Super Admin | Enterprise owner | Enterprise Admin (`tenant_admin`) | Internal user, provider, customer, other business |
|---|---|---|---|---|
| Manage forms, assign, pending list | Yes | No | No | No |
| Set up the Enterprise | No | Yes, once | No | No |
| View and edit form details, history | Any Enterprise | Own | Own | No |
| Read custom values | Yes | Own | Own | No |

* Custom values are returned only by the `form-details` APIs. They are not on `GET /enterprises/{id}`, which any signed-in user can call.
* The Enterprise Admin row depends on Auth sending `tenant_role` for the user. Check once on staging.
* The existing `PUT /enterprises/{id}` is unchanged: any staff of the business, internal users included, can still change built-in Enterprise fields with it, and it does
  not apply form rules.

## Migration and rollout (no disruption)

* Existing Enterprises need nothing. They keep working and can be viewed and edited.
* Nothing is required until `ENTERPRISE_FORM_REQUIRED_FROM` is set. An explicit assignment always applies, also before that.
* From that time, a tenant without an assignment waits (`awaiting_form_assignment`), and neither `POST /me/setup` nor `POST /enterprises` creates its Enterprise. Nothing
  falls back to the default silently.
* Tenants created before that time are exempt **only if** Auth's `/tenant/me` returns `createdAt`. That has not been confirmed. Without it every unassigned tenant counts as
  new, so register the earlier approved ones first with `POST /form-assignments/basic`.
* Older Enterprise forms made in the onboarding form builder (`onboarding_forms`) are not carried over. Recreate and publish them here.

Order:

1. Deploy and run `alembic upgrade head` (revision `x5e9c3a7b2d4`). Behaviour does not change.
2. Release the tenant web screens using `/me/setup-form` and `awaiting_form_assignment`.
3. Release the admin web: form builder, assignment after approval, pending list. Assigning a form before step 2 would leave that tenant unable to finish setup.
4. Register previously approved tenants that have no Enterprise as `basic`.
5. Set `ENTERPRISE_FORM_REQUIRED_FROM`.

## Files and images

File fields hold `{url, name, size, content_type}`. Upload with the existing `POST /api/v1/uploads/` first. Limits to know:

* That upload takes at most 100 MB and refuses `xls`, `ppt`, `txt` and `csv`. It answers `type`; send that as `content_type` in the value.
* **That upload's download link needs no sign-in.** Anyone who has the link can open the file (the name is random). Do not collect identity or licence documents this way
  until private document storage is added for Enterprise fields.
* The type and size rules check what the request declares, not the uploaded file itself.

## Not included

Save as draft during setup, private document storage, reminders or notifications to the Super Admin about pending tenants, and approval of later edits.
