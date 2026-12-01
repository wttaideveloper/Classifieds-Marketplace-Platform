# Events and Trainings: business cancellations and manual registration rules

Revised booking document, §13–§14 (Events) and §17.1 (Trainings). Implemented on branch `shree`, uncommitted. Tested on SQLite only.
Deploy: `alembic upgrade heads` (new migration `a7c0d3e6f9b2`, after `z6b9c2d5e7a1`: nullable columns only).

## 1. Business cancels one Event attendee (§14.1)

`DELETE /api/v1/events/{event_id}/registrations/{reg_id}?reason=...`
or `POST /api/v1/events/{event_id}/registrations/{reg_id}/cancel` with body `{"reason": "..."}`.

| Who | Reason | What happens |
|---|---|---|
| The attendee (their own registration) | optional | `cancelled_by_customer`. Seat released. Refunds still use the existing refund request flow |
| Organizer (Enterprise Admin / owner staff) | **required**, else 422 `CANCELLATION_REASON_REQUIRED` | `cancelled_by_merchant`, seat released, QR invalid, order settled (below), attendee told the reason |

How the order is settled when the organizer cancels:
- **Paid online** (`POST /payments`, `event_order`): a full refund is sent to the gateway. The customer gets "refund initiated" now and
  "refund completed" later. A refund that fails stays `failed` (retry with `POST /refunds/{id}/retry`); the registration stays cancelled.
- **Payment started but not paid:** the payment attempt is cancelled; the order becomes `cancelled`.
- **Paid outside the payments module:** the order becomes `refund_requested` with the reason, so the business refunds it with
  `POST /events/{id}/orders/{order_id}/refund`.

**Response:** `{"message", "cancelled_by", "cancel_reason", "refund": {refund_id, status, amount, currency} | null}`.

**Notification:** "Your registration for {Event} has been cancelled by the organizer. Reason: {reason}". Other attendees are not
affected.

**New registration fields:** `cancel_reason`, `cancelled_at`, `cancelled_by` (user id), `cancelled_by_role` (`customer` | `merchant`).

## 2. Cancel the whole Event (§14.4)

`PATCH /api/v1/events/{id}/status` with `{"status": "cancelled", "reason": "..."}`. The reason is now passed through. It is not
mandatory; without one the text "The event was cancelled" is used.

In order:
1. Attendees are notified ("… has been cancelled. Reason: …").
2. Every `confirmed` registration becomes `cancelled_by_merchant` with the reason. Already `attended` stays as it is.
3. Waitlist entries (`waiting` / `payment_pending`) become `cancelled`.
4. Orders: paid online → full refund; unpaid → `cancelled`; paid outside the module → `refund_requested`.
5. An `event_cancel_registrations` audit row records the counts.

A payment that still succeeds afterwards for a cancelled order is flagged for refund (`needs_reconciliation`), never confirmed.

## 3. Manual Event registration, i.e. Add Attendee / walk-in (§13)

`POST /api/v1/events/{id}/walk-in` now follows the document by default:

| Case | Result |
|---|---|
| Free event, in person | Allowed, as before |
| Hybrid event | Allowed (physical participation) |
| Virtual (`online`) event | 422 `VIRTUAL_MANUAL_REGISTRATION_NOT_ALLOWED` |
| Paid event | 422 `PAID_MANUAL_REGISTRATION_NOT_AVAILABLE` while `EVENT_WALK_IN_PAID_ENABLED=false` (default) |
| Outside the registration window | 400 (same as online registration) while `EVENT_WALK_IN_AFTER_REGISTRATION_CLOSE=false` (default) |

**Change from before:** paid walk-ins and walk-ins after registration closes used to be allowed. Set those two settings to `true` on
the server to keep the old behaviour once the client approves it.

## 4. Business cancels one Training enrolment (§17.1)

`DELETE /api/v1/trainings/{id}/enrolments/{enrol_id}?reason=...`
or `POST /api/v1/trainings/{id}/enrolments/{enrol_id}/cancel` with `{"reason": "..."}`.

- **Staff (admin / provider / super_admin, tenant-checked):**
  - The reason is required (422 `CANCELLATION_REASON_REQUIRED`) and the enrolment becomes `cancelled_by_merchant`.
  - Order paid online: full refund through the gateway.
  - Pending (held) order: `cancelled`, and its hold is cleared.
  - Paid outside the module: `refund_requested`.
  - The learner gets "Your enrolment in {Training} has been cancelled. Reason: {reason}". The seat goes to the waitlist and learning
    history is kept.
- **The learner (own enrolment), or a staff member cancelling their own:** reason optional, `cancelled_by_customer`, nothing
  refunded automatically.
- **Response:** `{id, status, cancelled_by, cancel_reason, refund, waitlist_promoted?}`.
- **`GET /trainings/{id}/enrolments`:** each item now also has `cancel_reason`, `cancelled_at`, `cancelled_by`.

## Still open from the gap list

- Cancelling a whole Training (§17.3) does not yet refund enrolled learners automatically.
- Paid Event checkout is still the existing stub: the order is created already confirmed, with no pending payment or seat hold.
  Events therefore don't yet follow "Pending Payment → verify → Confirmed" (§12.2).
- Remaining items: reminders before the payment deadline and configurable Event/Training reminders (7, 8); unified bookings and
  calendar views (9); Super Admin all-bookings view and exception alerts (10); Google/Outlook sync and automatic meetings (11);
  product reservations (12).
