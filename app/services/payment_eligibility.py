"""Fulfillment and cleared funds are required even for forced settlement runs."""
from datetime import timedelta
from uuid import UUID
from app.models.payment_model import PaymentEvidence
from app.services.payment_policy import read


def fulfillment_at(db, payment):
    if payment.purchase_type == "subscription_cycle":
        from app.models.payment_model import SubscriptionCycle
        from app.models.cart_model import Order
        cycle = db.get(SubscriptionCycle, UUID(payment.purchase_id))
        if not cycle:
            return None
        if cycle.fulfillment_order_id:
            order = db.get(Order, cycle.fulfillment_order_id)
            return order.delivered_at if order and order.status == "delivered" else None
        return cycle.completed_at
    if payment.purchase_type == "cart_order":
        from app.models.cart_model import Order
        row = db.get(Order, UUID(payment.purchase_id))
        return row.delivered_at if row and row.status == "delivered" else None
    if payment.purchase_type == "service_order":
        from app.models.service_booking_model import ServiceBooking
        row = db.get(ServiceBooking, UUID(payment.purchase_id))
        return row.completed_at if row and row.status == "completed" else None
    row = db.get(PaymentEvidence, payment.id)
    return row.fulfilled_at if row else None


def eligibility(db, payment, now):
    evidence = db.get(PaymentEvidence, payment.id)
    fulfilled = fulfillment_at(db, payment)
    reasons = []
    if payment.status not in ("succeeded", "partially_refunded", "refunded") or payment.needs_reconciliation:
        reasons.append("payment_not_verified")
    if not fulfilled:
        reasons.append("fulfillment_unverified")
    eligible_at = fulfilled + timedelta(days=read(db)["hold_days"]) if fulfilled else None
    if eligible_at and eligible_at > now:
        reasons.append("holding_period")
    if not evidence or evidence.clearing_status != "cleared" or not evidence.cleared_at or evidence.cleared_at > now:
        reasons.append("funds_not_cleared")
    if evidence and evidence.disputed:
        reasons.append("disputed")
    return {"eligible": not reasons, "eligible_at": eligible_at, "reasons": reasons}


def eligible(db, payment, now):
    return eligibility(db, payment, now)["eligible"]
