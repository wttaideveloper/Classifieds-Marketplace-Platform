# Cancelled purchases in Transactions and Invoices

Covers event registrations, product orders, service bookings and training enrolments. No database migration.

## What changes in the responses

`GET /api/v1/payments` and `GET /api/v1/payments/{id}`:

| Situation | `status` | `payment_status` |
|---|---|---|
| Paid, purchase cancelled, no refund yet | `cancelled` (label "Cancelled (paid, not refunded)") | `succeeded` |
| Refund approved or processing on a cancelled purchase | `refunded` / `partially_refunded` (label "Refund in progress", amount in `refund_pending_amount`) | unchanged until completed |
| Refund completed | `refunded` / `partially_refunded` (`refunded_amount`) | the same |
| Not yet captured, purchase cancelled | `cancelled` | the stored state |
| Cancelled, the app holds no payment (`record_type: cancelled_purchase`) | `cancelled` | `no_payment_record` |

New fields: `record_type`, `payment_status`, `purchase_status`, `purchase_cancelled_at`, `cancel_reason`, `refund_status`, `refund_pending_amount`.

`GET /api/v1/invoices`: an invoice whose purchase is cancelled reads `cancelled`, `refunded` or `partially_refunded` in `status`; `document_status` keeps `issued` / `void`.
New fields: `document_status`, `purchase_type`, `purchase_id`, `purchase_status`, `purchase_cancelled_at`, `cancel_reason`, `refund_status`, `refunded_amount`.

The stored payment and invoice are never rewritten: refunds, settlements and finance reports work from the money that actually moved.

## Cancelled purchases without a payment

A registration, order, booking or enrolment that was cancelled and has no payment record (free, or checkout recorded it without taking money online) appears in the
**customer's** `GET /api/v1/payments` with `record_type: cancelled_purchase`, `actions: []` and `invoice_id: null`. `purchase_type` is `event_order`, `cart_order`,
`service_order` or `training_order`, or `event_registration` / `training_enrolment` when there is no order at all (amount 0).

There is **no invoice** for these, because nothing was billed. Business and admin lists show real payments only.

## Limits

* A paid product order is cancelled only after the store approves the request. Until then it reads as paid.
* `status=` filters on what is shown for a customer, and on the stored state for a business or admin.
* A customer cancelling their own paid event registration or training enrolment releases the seat but starts no refund (unchanged).
* Cancelling a whole training does not cancel its enrolments, so their payments keep reading as before (unchanged).
* Registrations and enrolments cancelled before cancellation dates were recorded, and unpaid seat holds that lapsed, are not listed.
