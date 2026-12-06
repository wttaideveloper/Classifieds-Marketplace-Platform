# Cart kept until paid, Trainings in the unified calendar, `customer_name` on payments

Status: implemented on branch `shree`, tested on SQLite only (fake gateways). Nothing is committed or deployed.
**Needs `alembic upgrade heads`** (migration `c9e2f5a8b1d4`: two nullable columns, `pay_payments.customer_name` and `carts.checkout_order_id`).

## 1. Cart is kept until payment succeeds

`POST /api/v1/cart/checkout` used to convert the cart and delete its items, so an abandoned or failed payment left the shopper with an empty cart.
That was intentional-looking in the code, and there was no API to restore it. It now **keeps the cart**.

| Step | What happens |
|---|---|
| `POST /cart/checkout` | creates the pending, unpaid order and reserves stock. **The cart and its items stay.** The order's id is saved on the cart |
| `GET /cart/` | now returns **`pending_order_id`**: the unpaid order the cart made, or `null` |
| `POST /payments` + `/verify` succeeds | the order becomes `confirmed`, and **only the ordered quantities leave the cart**. Anything added after checkout stays |
| payment fails, is cancelled, or is abandoned | the cart is untouched. Nothing to restore, so **no restore API is needed** |
| `POST /cart/orders/{id}/cancel` on the unpaid order | stock goes back; the cart is still there and `pending_order_id` becomes `null` |
| `POST /cart/checkout` again | the earlier **unpaid** order is cancelled (`cancel_reason: "Replaced by a new checkout"`), its stock is restored **once**, and a new order is made. Stock is never held twice |
| `POST /cart/checkout` while a payment for the earlier order is processing, authorized or in review | **409** `{"code": "CHECKOUT_PAYMENT_IN_PROGRESS", "order_id": ...}`. The order being paid is not touched |

- Stock stays reserved while the unpaid order exists. There is still **no automatic expiry** of unpaid product orders (an open decision), so an abandoned
  order holds its stock until the shopper checks out again or cancels it.
- Mobile and web: stop assuming the cart is empty after checkout. Show the cart as normal, and use `pending_order_id` to resume payment for that order.

## 2. Trainings in `GET /api/v1/calendar`

Only live sessions were mapped before, so a Training with no live session never appeared. A **published or completed Training that has a `start_date`** is now
one entry of its own, whatever its delivery mode and whether or not anyone is enrolled.

- `kind: "training"`, `module: "training"`, `id: "training:{training_id}"`, `detail_path: /api/v1/trainings/{id}`, `meeting: null`.
- `starts_at` is `start_date` at `start_time`, and `ends_at` is `end_date` at `end_time`, in the requested `timezone`. One entry spans the whole period, for example
  Nov 28 2026 to Jan 30 2027. The entry is returned for any range that overlaps it, with its full span, so the frontend clips it to the days shown.
- A date saved without a time uses the Training's daily start time. With no end time the last day counts in full (ends 23:59). With no `end_date` the entry is one hour.
- `attendees`: enrolled count, `capacity`, and `pending_payment`. `status`: `scheduled`, `completed` or `cancelled` (cancelled only with `include_cancelled`).
- **Live sessions stay separate** `training_session` entries, so the frontend can draw both.
- Same scoping as the rest of the feed: Enterprise Admin = their business, Provider = Trainings they instruct (`instructor_id`), Super Admin = platform (read-only). The `modules` filter applies.
- Drafts, pending approval and Trainings without a `start_date` are not shown. The feed's range limit (62 days) is unchanged.

## 3. `customer_name` on payments

`PaymentResponse.customer_name` (`GET /payments`, `GET /payments/{id}`, and the create/verify responses). It is stored on the payment when it is made, with this order:

1. `billing.name`, when sent.
2. The name the purchase carries: the cart order's shipping name, the booking's customer name, or the event / training participant name.
3. The caller's own name, when the caller is the one paying.

- **Never an admin's name**: on a custom payment made by a business for a customer, the name is `null` unless `billing.name` is sent.
- **Existing payments** have no stored name. For those the API reads the purchase's name, in one batched lookup per page of the list. Nothing is rewritten.
- It is `null` only when no name is known anywhere, so the frontend still needs a fallback for that.
- For a custom payment, send `billing.name` (the customer's name from your user record) if you want it to show. The backend does not look names up in the identity service.
