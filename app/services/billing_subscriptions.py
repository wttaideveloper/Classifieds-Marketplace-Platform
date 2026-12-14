"""Recurring billing uses the existing tax, payment, invoice and reconciliation pipeline."""
import calendar
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID
from fastapi import HTTPException
from app.core.payment_access import PayActor
from app.models.payment_model import BillingSubscription, Payment, SavedPaymentMethod, SubscriptionCycle, SubscriptionPlan
from app.schemas.payment_schema import Billing, PaymentRequest, RetryRequest
from app.services import currency_service, finance_audit, payment_routing, payment_service

_locks = [threading.Lock() for _ in range(64)]


@contextmanager
def subscription_lock(db, id):
    # A separate connection retains this lock across payment_service commits.
    key = UUID(str(id)).int % (2 ** 63 - 1)
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy import text
        with db.get_bind().engine.connect() as conn:
            acquired = conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar()
            if not acquired:
                raise HTTPException(409, "Subscription billing is already being processed")
            try:
                yield
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
    else:
        with _locks[key % len(_locks)]:
            yield


def next_period(start, interval, count, anchor):
    if interval in ("day", "week"):
        return start + timedelta(days=count * (7 if interval == "week" else 1))
    months = count * (12 if interval == "year" else 1)
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    month += 1
    return start.replace(year=year, month=month, day=min(anchor.day, calendar.monthrange(year, month)[1]))


def visible(db, actor, subscription_id, lock=False):
    query = db.query(BillingSubscription).filter_by(id=subscription_id)
    row = (query.with_for_update() if lock else query).first()
    if not row or not (actor.is_super_admin or row.customer_user_id == actor.user_uuid or
                       (actor.role == "merchant" and row.tenant_id == actor.tenant_id)):
        raise HTTPException(404, "Subscription not found")
    return row


def public(row):
    return {k: getattr(row, k) for k in ("id", "plan_id", "tenant_id", "customer_user_id", "provider", "status", "plan_snapshot",
                                        "next_billing_at", "cancel_at_period_end", "cancelled_at", "consent_at", "created_at")}


def create_plan(db, actor, body):
    if actor.is_super_admin:
        if body.tenant_id is None:
            raise HTTPException(422, "tenant_id is required for a Super Admin: say which business the plan is for")
    else:
        if actor.role != "merchant":
            raise HTTPException(403, "You can manage only your own enterprise's plans")
        if actor.tenant_id is None:
            raise HTTPException(403, "Your business could not be determined. Sign in again")
        if body.tenant_id is not None and body.tenant_id != actor.tenant_id:
            raise HTTPException(403, "You can manage only your own enterprise's plans")
        body.tenant_id = actor.tenant_id             # derived on the server, never from the body
    currency_service.require_active_currency(db, body.currency)
    if body.kind == "product":
        from app.models.product_model import Product
        try:
            product = db.get(Product, UUID(body.item_reference))
        except ValueError:
            raise HTTPException(422, "A product plan requires a catalog product UUID")
        if not product or product.tenant_id != body.tenant_id or product.is_deleted:
            raise HTTPException(404, "Enterprise product not found")
    row = SubscriptionPlan(**body.model_dump())
    db.add(row)
    db.flush()
    finance_audit.record(db, actor, "plan_created", "subscription_plan", row.id, tenant_id=row.tenant_id)
    db.commit()
    return row


def subscribe(db, actor, body):
    creation_key = f"{actor.id}:{body.request_id}"
    previous = db.query(BillingSubscription).filter_by(creation_key=creation_key).first()
    if previous:
        if previous.plan_id != body.plan_id or previous.saved_method_id != body.saved_method_id:
            raise HTTPException(409, "Request id already used for another subscription")
        return public(previous)
    plan = db.get(SubscriptionPlan, body.plan_id)
    if not plan or not plan.active:
        raise HTTPException(404, "Active plan not found")
    if plan.kind == "product" and body.shipping is None:
        raise HTTPException(422, "Product subscriptions require a delivery address")
    provider = payment_routing.for_tenant(db, plan.tenant_id)[0]
    # Additional providers must implement an authenticated recurring mandate before enabling them.
    if provider not in ("stripe", "paypal", "plaid", "test"):
        raise HTTPException(422, "This gateway does not yet support automatic recurring mandates")
    method = payment_service._saved_method(db, actor, body.saved_method_id, provider)
    from app.services.payment_method_service import is_expired
    if is_expired(method):
        raise HTTPException(422, "The saved payment method has expired")
    if provider != "test" and not method.recurring_ready:
        raise HTTPException(422, "Complete payment method setup with recurring consent first")
    now = datetime.utcnow()
    snapshot = {k: str(getattr(plan, k)) for k in ("name", "kind", "item_reference", "amount", "currency", "interval", "interval_count")}
    row = BillingSubscription(plan_id=plan.id, tenant_id=plan.tenant_id, customer_user_id=actor.user_uuid, customer_email=actor.email, creation_key=creation_key,
                              saved_method_id=method.id, provider=provider, billing=body.billing.model_dump(exclude_none=True),
                              plan_snapshot=snapshot, anchor_at=now, next_billing_at=now, consent_at=now)
    row.shipping = body.shipping.model_dump() if body.shipping else None
    db.add(row)
    from sqlalchemy.exc import IntegrityError
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        previous = db.query(BillingSubscription).filter_by(creation_key=creation_key).first()
        if previous and previous.plan_id == body.plan_id and previous.saved_method_id == body.saved_method_id:
            return public(previous)
        raise HTTPException(409, "Subscription creation is already being processed")
    finance_audit.record(db, actor, "subscription_created", "subscription", row.id, tenant_id=row.tenant_id)
    db.commit()
    process_one(db, row.id, now)
    return public(db.get(BillingSubscription, row.id))


def payable(db, actor, cycle_id):
    from app.services.payment_payables import Payable, PayLine
    try:
        cycle = db.get(SubscriptionCycle, UUID(str(cycle_id)))
    except ValueError:
        raise HTTPException(422, "Invalid billing cycle id")
    if not cycle:
        raise HTTPException(404, "Billing cycle not found")
    sub = visible(db, actor, cycle.subscription_id)
    if actor.user_uuid != sub.customer_user_id or sub.status == "cancelled":
        raise HTTPException(403, "Only the subscriber may pay an active billing cycle")
    snapshot = sub.plan_snapshot
    return Payable(purchase_type="subscription_cycle", purchase_id=str(cycle.id), tenant_id=sub.tenant_id,
                   payer_user_id=sub.customer_user_id, payer_email=sub.customer_email, currency=snapshot["currency"],
                   lines=[PayLine(snapshot["name"], Decimal(snapshot["amount"]), category=snapshot["kind"])],
                   description=snapshot["name"], country=sub.billing.get("country"), state=sub.billing.get("state"),
                   extra={"subscription_provider": sub.provider, "subscription_id": str(sub.id)})


def process_one(db, subscription_id, now):
    with subscription_lock(db, subscription_id):
        return _process_one(db, subscription_id, now)


def _process_one(db, subscription_id, now):
    sub = db.query(BillingSubscription).filter_by(id=subscription_id).populate_existing().with_for_update().one()
    if sub.status in ("cancelled", "unpaid") or sub.next_billing_at > now:
        return
    if sub.cancel_at_period_end:
        sub.status, sub.cancelled_at = "cancelled", now
        db.commit()
        return
    cycle = db.query(SubscriptionCycle).filter_by(subscription_id=sub.id, period_start=sub.next_billing_at).first()
    if cycle is None:
        snapshot = sub.plan_snapshot
        cycle = SubscriptionCycle(subscription_id=sub.id, period_start=sub.next_billing_at,
                                  period_end=next_period(sub.next_billing_at, snapshot["interval"], int(snapshot["interval_count"]), sub.anchor_at))
        db.add(cycle)
        db.flush()
        if snapshot["kind"] == "product":
            create_refill_order(db, sub, cycle)
    actor = PayActor(str(sub.customer_user_id), None, sub.customer_email, "customer")
    # Recover a crash after payment commit but before cycle linking by the durable purchase id.
    payment = db.query(Payment).filter_by(purchase_type="subscription_cycle", purchase_id=str(cycle.id)).order_by(Payment.created_at.desc()).first()
    if payment is not None and not payment.gateway_order_id and (payment.status == "created" or payment.needs_reconciliation):
        if datetime.utcnow() - payment.created_at > timedelta(hours=5):
            sub.status, cycle.status = "past_due", "reconciliation"
            db.commit()
            return
        method = payment_service._saved_method(db, actor, sub.saved_method_id, sub.provider)
        payment, _ = payment_service._start_at_gateway(db, payment, method, None, None)
    if payment is None:
        body = PaymentRequest(purchase_type="subscription_cycle", purchase_id=str(cycle.id), saved_method_id=sub.saved_method_id,
                              billing=Billing(**sub.billing), currency=sub.plan_snapshot["currency"])
        payment, _ = payment_service.create_payment(db, actor, body, idempotency_key=f"cycle-{cycle.id}")
    cycle.payment_id = payment.id
    cycle.attempts = payment.attempt_no
    if payment.status in payment_service.PAID:
        cycle.status, cycle.retry_at = ("refunded" if payment.status == "refunded" else "paid"), None
        sub.status, sub.next_billing_at = "active", cycle.period_end
    elif payment.failure_code in ("gateway_timeout", "network_error", "gateway_unavailable"):
        sub.status, cycle.status = "past_due", "reconciliation"
    elif payment.status in ("failed", "expired", "cancelled") and not payment.needs_reconciliation:
        sub.status, cycle.status = "past_due", "failed"
        if cycle.attempts >= 3 or payment.status == "cancelled":
            sub.status = "unpaid"
            release_refill(db, cycle)
        elif cycle.retry_at is None:
            cycle.retry_at = now + timedelta(days=cycle.attempts)
        elif cycle.retry_at <= now:
            # Clear the retry deadline before the payment operation commits.
            cycle.retry_at = None
            payment, _ = payment_service.retry_payment(db, actor, payment.id, RetryRequest(saved_method_id=sub.saved_method_id))
            cycle.payment_id, cycle.attempts = payment.id, payment.attempt_no
            if payment.status in payment_service.PAID:
                cycle.status, sub.status, sub.next_billing_at = "paid", "active", cycle.period_end
    else:
        cycle.status = "requires_action" if payment.status == "requires_action" else "processing"
        sub.status = "past_due" if cycle.status == "requires_action" else "pending"
    db.commit()


def run_due(db, now=None):
    now = now or datetime.utcnow()
    ids = [id for (id,) in db.query(BillingSubscription.id).filter(BillingSubscription.next_billing_at <= now,
            BillingSubscription.status.in_(("pending", "active", "past_due"))).limit(200).all()]
    result = {"processed": 0, "failed": 0}
    for id in ids:
        try:
            process_one(db, id, now)
            result["processed"] += 1
        except Exception:
            db.rollback()
            result["failed"] += 1
            __import__("logging").getLogger(__name__).exception("Subscription processing failed: %s", id)
    return result


def cancel(db, actor, id, body):
    with subscription_lock(db, id):
        return _cancel(db, actor, id, body)


def _cancel(db, actor, id, body):
    sub = visible(db, actor, id, lock=True)
    if sub.status == "cancelled":
        return public(sub)
    sub.cancel_at_period_end = body.at_period_end
    if not body.at_period_end or sub.status in ("unpaid", "past_due"):
        sub.status, sub.cancelled_at = "cancelled", datetime.utcnow()
    finance_audit.record(db, actor, "subscription_cancelled", "subscription", sub.id,
                         after={"at_period_end": body.at_period_end}, tenant_id=sub.tenant_id)
    db.commit()
    return public(sub)


def create_refill_order(db, sub, cycle):
    from app.models.product_model import Product
    from app.models.cart_model import Order, OrderItem
    product = db.query(Product).filter_by(id=UUID(sub.plan_snapshot["item_reference"])).with_for_update().first()
    if not product or product.is_deleted or not product.product_status or product.status not in ("active", "published"):
        raise HTTPException(409, "The refill product is unavailable")
    if product.stock_quantity is not None and product.stock_quantity < 1:
        raise HTTPException(409, "The refill product is out of stock; no charge was attempted")
    address = sub.shipping or {}
    order = Order(user_id=sub.customer_user_id, tenant_id=sub.tenant_id, status="pending",
                  total=float(sub.plan_snapshot["amount"]), currency=sub.plan_snapshot["currency"], stock_reduced=True)
    for key, value in address.items():
        setattr(order, "shipping_" + key, value)
    db.add(order)
    db.flush()
    debited = 0
    if product.stock_quantity is not None:
        product.stock_quantity -= 1
        debited = 1
    db.add(OrderItem(order_id=order.id, product_id=product.id, product_name=product.product_name, sku=product.sku,
                     quantity=1, unit_price=float(sub.plan_snapshot["amount"]), line_total=float(sub.plan_snapshot["amount"]),
                     currency=sub.plan_snapshot["currency"], stock_debited=debited))
    cycle.fulfillment_order_id = order.id


def release_refill(db, cycle):
    if not cycle.fulfillment_order_id:
        return
    from app.models.cart_model import Order
    from app.services.order_service import restock
    order = db.get(Order, cycle.fulfillment_order_id)
    if order and order.status == "pending":
        restock(db, order)
        order.status = "cancelled"


def on_paid(db, payment):
    from app.models.cart_model import Order
    cycle = db.get(SubscriptionCycle, UUID(payment.purchase_id))
    if cycle:
        cycle.payment_id = payment.id
        if cycle.fulfillment_order_id:
            order = db.get(Order, cycle.fulfillment_order_id)
            if order and order.status == "pending":
                order.status = "confirmed"
                order.total = float(payment.total_amount)


def order_id(db, payment):
    if payment.purchase_type == "cart_order":
        return UUID(payment.purchase_id)
    if payment.purchase_type == "subscription_cycle":
        cycle = db.get(SubscriptionCycle, UUID(payment.purchase_id))
        return cycle.fulfillment_order_id if cycle else None
    return None
