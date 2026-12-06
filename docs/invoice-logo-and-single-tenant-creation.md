# Invoice PDF logo, and single-tenant creation of Trainings, Events and Programs

Status: implemented on branch `shree`. Tested on SQLite only.

## 1. Invoice PDF logo

The invoice PDF now draws the business's logo at the top left, above its name. It was never drawn before: `logo_url` was saved but ignored by
the PDF generator.

**Frontend flow (unchanged endpoints):**
1. `POST /api/v1/uploads/` with the image. It returns `{"url": "/api/v1/uploads/{folder}/{file}"}`.
2. `PUT /api/v1/invoices/templates` with `{"logo_url": "<that url>"}`.
3. `GET /api/v1/invoices/templates` now also returns **`logo_status`**, which says whether the logo will appear:

| `logo_status` | Meaning |
|---|---|
| `none` | no `logo_url` saved |
| `ok` | it will be drawn |
| `external_url_not_rendered` | the address is not one of this platform's uploads. **Only logos uploaded with `POST /uploads/` are drawn**; the server never fetches an address over the network |
| `file_not_found` | the upload no longer exists |
| `unsupported_format` | not a real image. Use PNG, JPEG, GIF, BMP or WebP (**SVG is not supported**) |
| `too_large` | over 3 MB or over 4000 px on a side |

- **Failure behaviour:** a logo problem never stops an invoice. The PDF is made without it.
- **Display:** the picture is scaled to fit a 48 x 20 mm box, keeping its proportions.
- **Scope:** it applies to every invoice, credit note and debit note downloaded after the template is saved. This includes ones issued
  earlier, because the PDF is drawn when downloaded. The invoice's numbers and wording are not changed.
- **Frontend:** show a warning on the logo field whenever `logo_status` is not `ok` or `none`.

## 2. Single-tenant creation (Trainings, Events, Programs)

An **Enterprise Admin or Provider** can create only under their own business. The server derives their business itself (the token's tenant,
else the enterprise recorded for the user, else the identity service). Nothing in the request body can widen it.

| Request names | Result |
|---|---|
| another business's `enterprise_id` | **403** `Not authorized for this enterprise/tenant` |
| another business's `location_id` (with or without an `enterprise_id`) | **403** |
| a `tenant_id` in the body | **ignored**: never trusted, never a way to choose the business. The listing is saved under the caller's own business |
| a caller whose business cannot be determined | **403** `Your business could not be determined. Sign in again` |
| an `enterprise_id` or `location_id` that does not exist | **404** |
| the caller's own enterprise and location | created, and saved under the caller's business |

- **Fix:** before this change the check ran only for roles *other than* admin, so an **Enterprise Admin skipped it**. The tenant also came
  from a token claim that may be missing. The same weakness was in Programs and is fixed there too.
- **Tenant saved:** `tenant_id` is always taken from the enterprise, never from the body.
- **Order of checks:** the tenant check runs first, before the form configuration or anything else of the business is read, and nothing is saved on a 403.
- **Edits:** these already could not move a listing to another business (the update schemas don't take `tenant_id` or `enterprise_id`; Event update protects them).
- **Endpoints:** `POST /api/v1/trainings/`, `POST /api/v1/events/`, `POST /api/v1/programs/`.
- **Products and Services:** these already enforced the same rule (`validate_catalog_write`).
- **Not covered:** a Super Admin is not single-tenant. The create endpoints don't offer that role anyway.
