# Service bookings: rescheduling, attendance and permissions

Migration `x4f7a0b3c5e9` (table `service_booking_reschedules`, one pending per booking). OpenAPI: `docs/service-bookings.openapi.json`.
Errors are `{"detail": {"message", "code", ...}}`.

## Settings (all configurable)

| Setting | Default | Meaning |
|---|---|---|
| `SERVICE_BOOKING_RESCHEDULE_PROPOSAL_HOLD_MINUTES` | 30 | An admin proposal holds its slot this long |
| `SERVICE_BOOKING_RESCHEDULE_REQUEST_HOLD_MINUTES` | 1440 | A customer request holds its slot this long |
| `SERVICE_BOOKING_RESCHEDULE_MIN_NOTICE_MINUTES` | 120 | Needed before the ORIGINAL start to create a request / proposal |
| `SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED` | 2 | Accepted reschedules per booking |
| `SERVICE_BOOKING_CHECK_IN_MINUTES_BEFORE` | 15 | Start Session opens this long before the start |

A hold always ends at the earlier of its deadline and the original start.

## Rescheduling

| Call | Who | Body |
|---|---|---|
| `POST /service-bookings/{id}/reschedule-requests` | the booking's customer | `{"new_starts_at": "2026-12-03T11:00:00+05:30", "reason": "optional"}` |
| `POST /service-bookings/{id}/reschedule-proposals` | the business's Enterprise Admin | `{"new_starts_at": "...", "reason": "required, 3+ characters"}` |
| `GET /service-bookings/{id}/reschedules` | anyone who can see the booking | |
| `POST /service-bookings/reschedules/{rid}/accept` | the other side | `{"reason": "optional"}` |
| `POST /service-bookings/reschedules/{rid}/decline` | the other side | `{"reason": "optional"}` |
| `POST /service-bookings/reschedules/{rid}/withdraw` | the side that made it | `{"reason": "optional"}` |

Response (`RescheduleOut`):

```json
{"id": "…", "booking_id": "…", "kind": "customer_request", "status": "pending",
 "old_starts_at": "2026-12-03T10:00:00+05:30", "old_ends_at": "2026-12-03T11:00:00+05:30",
 "new_starts_at": "2026-12-03T11:00:00+05:30", "new_ends_at": "2026-12-03T12:00:00+05:30",
 "reason": "Meeting moved", "decision_reason": null, "requested_by_role": "customer", "decided_by_role": null,
 "hold_expires_at": "2026-11-30T13:00:00+05:30", "created_at": "2026-11-29T13:00:00+05:30", "decided_at": null}
```

`kind`: customer_request | admin_proposal. `status`: pending | accepted | declined | withdrawn | expired | closed (closed = a cancellation request,
cancellation or attendance took precedence).

Rules: only a `confirmed` booking; same service; the booked price is kept (no payment/refund change); 2 h notice before the original start at creation
(an open one is not invalidated later); one pending at a time; declined/withdrawn/expired/closed do not count towards the limit; the new slot is checked
(schedule, blocked periods, notice window, capacity, the provider's other bookings) at creation **and at acceptance** and held meanwhile; the booking keeps
its original time and seat until acceptance, which moves the same booking (id, reference, payments, history kept) and releases the old seat.

Errors: 403 `NOT_ALLOWED`, `SUPER_ADMIN_READ_ONLY`; 404 `RESCHEDULE_NOT_FOUND`; 409 `RESCHEDULE_NOT_ALLOWED`, `RESCHEDULE_TOO_LATE`, `RESCHEDULE_LIMIT_REACHED`,
`RESCHEDULE_ALREADY_OPEN`, `RESCHEDULE_EXPIRED`, `RESCHEDULE_NOT_PENDING`, `SLOT_FULL`, `SLOT_BLOCKED`, `SLOT_NOT_BOOKABLE`, `PROVIDER_UNAVAILABLE`,
`SLOT_IN_THE_PAST`, `SERVICE_NOT_BOOKABLE`; 422 `SLOT_NOT_OFFERED`, `SAME_TIME`, `INVALID_STARTS_AT`, `REASON_REQUIRED`.

Booking answers add `can_reschedule` (customer: may request; Enterprise Admin: may propose), `reschedule_blocked_reason`, `reschedule_count`,
`active_reschedule` (the pending one, same fields as above).

History actions: `reschedule_requested`, `reschedule_proposed`, `rescheduled`, `reschedule_declined`, `reschedule_withdrawn`, `reschedule_expired`,
`reschedule_closed`.

Notifications: `service_booking_reschedule_requested` (admins), `service_booking_reschedule_proposed` (customer), `service_booking_rescheduled`
(customer and provider; admins too when the customer accepted a proposal), `service_booking_reschedule_declined` / `_withdrawn` / `_expired` (the other side).

## Attendance and permissions (`PATCH /service-bookings/{id}/status`)

| From | Enterprise Admin | Assigned Provider |
|---|---|---|
| pending (payment) | confirmed (once paid), cancelled | - |
| confirmed | in_progress, completed, no_show, cancelled | in_progress, completed, no_show |
| in_progress | completed | completed |

Timing: in_progress from 15 min before the start (409 `NOT_STARTED`, `opens_at`); completed once started (409 `NOT_STARTED`); no_show only after the end
(409 `NOT_ENDED`, `opens_at`). Completed, cancelled, no_show, expired are final. Super Admin: read only (403 `SUPER_ADMIN_READ_ONLY` on status changes,
payment recording, cancellation decisions and reschedules). `allowed_statuses` (staff) is what the caller may do **right now** (role, status, clock, payment);
the backend checks again on every call. Every change is in the booking history.

## Accept / decline by e-mail
When the business proposes a new time for a booking it made itself (or one with no app account) and the booking has a `customer_email`, that customer is
e-mailed an accept link and a decline link. No frontend work or sign-in: the API serves the confirmation page at
`/api/v1/service-bookings/reschedules/respond`. Opening a link changes nothing; the customer confirms with a button. Each link is signed, answers only its
proposal, and stops working when the proposal's hold ends or once it is answered or withdrawn.

* Hold for these proposals: `SERVICE_BOOKING_RESCHEDULE_EMAIL_PROPOSAL_HOLD_MINUTES` (1440), never past the original start. Others stay at 30 minutes.
* Set `PUBLIC_API_BASE_URL` (required in production for the links) and the e-mail settings (`SMTP_HOST`, `email_user`, `email_pass`).
* Accepting moves the same booking, updates the business calendar entry and sends the customer a revised invitation (same UID, next SEQUENCE).
