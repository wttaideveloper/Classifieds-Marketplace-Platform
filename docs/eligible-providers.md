# Eligible providers for Service assignment

`GET /api/v1/enterprises/{enterprise_id}/eligible-providers`

Who can be chosen as a Service's provider. Allowed: the Enterprise Admin of that business, and Super Admins (`403` for anyone else, `404` for an unknown enterprise, Super Admins only).

Individual provider's own business:

```json
{
  "enterprise_id": "6f1f7c2e-0d5b-4f5e-9a0d-9b6f0a4b1c11",
  "tenant_id": "a3b9d0f4-2a51-4c4b-8a43-52f1f4a7d9e2",
  "business_type": "individual_provider",
  "providers": [
    {"user_id": "1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f", "name": "Dr Meera Rao", "eligibility": "individual_provider"}
  ],
  "ineligible_reason": null,
  "team_members_checked": true
}
```

Send `providers[].user_id` as `provider_user_id` (and `name` as `provider_name`) on the Service.

## Who is listed

| `eligibility` | Who |
|---|---|
| `individual_provider` | the person whose approved application created this business, while the application is `approved` and the business is active. Their role stays tenant_owner / `admin` |
| `team_member` | active members of the business with the role `tenant_admin`, `internal_user` or `provider` |

A tenant_owner is never listed as a team member, so the owner of a corporate business is not assignable. `business_type` is `organisation` for every business that did not come from an individual application.

## Suspension, rejection, reinstatement

Nothing is stored: the list is worked out on each request.

| Change | Effect |
|---|---|
| Application suspended | `providers: []` (team members too), `ineligible_reason: "PROVIDER_SUSPENDED"`. The business becomes `inactive`, so new bookings are refused (`409 PHYSICIAN_NOT_ACCEPTING_BOOKINGS`) |
| Reinstated | listed again at once |
| Rejected | never eligible: rejection happens before approval, so no business is created |
| Business made inactive | `providers: []`, `ineligible_reason: "ENTERPRISE_INACTIVE"` (individual providers only) |

Suspension does **not** change Services or appointments that already name the provider: `provider_user_id` stays and booked appointments are not cancelled.

A passed licence or certificate expiry date does not remove eligibility by itself; a Super Admin suspends the application.

## Member list unavailable

The team comes from the identity service. If it cannot be read: a business from an individual application still lists that person, with `team_members_checked: false`; any other business gets `503 PROVIDER_CHECK_UNAVAILABLE`.

## Not enforced on save

`POST` / `PUT /api/v1/services` do not yet check `provider_user_id` against this list.
