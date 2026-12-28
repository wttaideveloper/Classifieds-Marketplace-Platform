# Enterprise self-service setup (no more Swagger linking)

An approved tenant owner signs in, the frontend asks `GET /api/v1/enterprises/me`, shows a one-time prefilled screen, and calls
`POST /api/v1/enterprises/me/setup`. The backend creates the Enterprise and links it to the owner's tenant. Nothing in a request names a tenant.

Auth contracts used (no new Auth work): the token's tenant claim, else `GET /api/v1/tenant/me` for the same token (`id`, `name`, `status`).

**Configurable setup forms** (added later, see [enterprise-forms.md](enterprise-forms.md)) add the state `awaiting_form_assignment`, the field `form_type` and the
`/me/setup-form` APIs. When `form_type` is `form`, use those instead of `/me/setup`.

## GET /api/v1/enterprises/me
Roles: Enterprise Owner (`admin`) and staff (`provider`). Returns 200 with a `state`:

| state | meaning | frontend |
|---|---|---|
| `ready` | exactly one Enterprise; it is in `enterprise` | go to the dashboard |
| `setup_required` | approved tenant, no Enterprise | show the setup screen; `prefill` has `business_short_name`, `business_legal_name`, `business_email`, `primary_contact_name`. `setup_allowed` is true for the owner only (`reason: OWNER_REQUIRED` for staff) |
| `tenant_not_active` | Auth reports a status other than `active` | "Your business is not active yet" |
| `multiple` | several Enterprises; listed in `enterprises`; the API never picks | show a chooser |
| `deactivated` | the business's Enterprise was deactivated | contact support |

Errors: `503 TENANT_LOOKUP_FAILED` (`retryable: true`, `Retry-After` header) when Auth cannot confirm the business; `403 NOT_AUTHORIZED` for customers.
An already-linked business is answered from the database without calling Auth.

## POST /api/v1/enterprises/me/setup
Owner only (`role admin`, and `tenant_role tenant_owner` when the session carries it). Body (unknown fields, including `tenant_id`, are rejected with 422):

```json
{"business_short_name": "Tester Shop", "business_legal_name": "Tester Shop Pvt Ltd", "business_email": "owner@testershop.com",
 "base_currency": "INR", "business_phone": null, "business_category": null, "business_description": null, "website": null}
```
Required: short name, legal name, email. `base_currency` is optional and must be an enabled currency. Everything else is completed later with `PUT /enterprises/{id}`.

* `201 {"created": true, "enterprise": {...}}` the Enterprise was created, `status` = `ENTERPRISE_SELF_SETUP_STATUS` (default `active`), linked to the owner's tenant.
* `200 {"created": false, "enterprise": {...}}` the business already had one: returned unchanged, nothing from the request applied (safe to retry or double-submit).
* Errors carry `detail.code`: `OWNER_REQUIRED` 403, `TENANT_NOT_ACTIVE` 403, `TENANT_MISMATCH` 403, `MULTIPLE_ENTERPRISES` 409 (with `enterprise_ids`), `ENTERPRISE_DEACTIVATED` 409, `BUSINESS_EMAIL_IN_USE` 409, `TENANT_LOOKUP_FAILED` 503 (retry).

Concurrency: submissions for one tenant serialise on a PostgreSQL advisory lock and re-check inside it; the unique `business_email` is the second guard. No migration.

## Tenant-isolation fixes on the existing Enterprise endpoints
* `PUT` and `DELETE /enterprises/{id}`: a tenant owner/staff can only change their own business's Enterprise (403 otherwise), and cannot reassign `tenant_id` to another business. Super Admin is unchanged.
* `POST /enterprises/`: for owner/staff the Enterprise is always saved under the caller's own business (a `tenant_id` in the body is ignored); a caller whose business cannot be determined gets 403. Super Admin may still name the tenant.
* Behaviour change to know about: an Enterprise with `tenant_id = null` (created by hand and never linked) can now only be edited by a Super Admin, who can link it with `PUT {"tenant_id": ...}`.

## Settings
| setting | default | |
|---|---|---|
| `ENTERPRISE_SELF_SETUP_STATUS` | `active` | status of an Enterprise created by setup (`draft` to hold it back) |
| `ENTERPRISE_SETUP_TENANT_STATUSES` | `active` | comma list of Auth tenant statuses allowed to set up |

## Not decided yet (needs the responsible team)
* Whether a tenant may own several Enterprises. Today the schema allows it and nothing enforces one; this feature creates at most one and reports `multiple` rather than choosing. A partial unique index (`tenant_id` where not deleted) needs a production duplicate check first.
* Whether new Enterprises should start `active` or `draft`.
