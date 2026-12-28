"""Refunds when a business cancels an Event registration or a Training enrolment (the Service bookings do the same in
service_booking_service.start_online_refund).

    paid online (POST /payments, purchase_type event_order / training_order)
        -> a refund is approved by the system and sent to the gateway (full by default). A refund that fails stays `failed` and can be
           retried with POST /refunds/{id}/retry: the cancellation is never undone.
    started but not paid (an open payment attempt)
        -> the attempt is cancelled, so the customer cannot pay for something that was cancelled
    paid outside the payments module (merchant / venue / older orders)
        -> nothing is sent to a gateway; the caller marks the order refund_requested so the business refunds it

Every function here except `settle_approved_refund` runs after the cancellation is committed and never raises.

An Event or Training refund the business APPROVES (POST /events/{id}/orders/{order_id}/refund/approve, the Training equivalent) goes through
`settle_approved_refund`, so the money really goes back: the shared Refund service sends it to the gateway, reverses the tax and issues the credit note.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.config import settings

logger = logging.getLogger(__name__)

PAID = ("succeeded", "partially_refunded")
OPEN = ("created", "requires_action")


def paid_online(db: Session, purchase_type: str, purchase_id) -> object | None:
    from app.models.payment_model import Payment

    try:
        with db.begin_nested():
            return (db.query(Payment).filter(Payment.purchase_type == purchase_type, Payment.purchase_id == str(purchase_id), Payment.status.in_(PAID))
                    .order_by(Payment.captured_at.desc()).first())
    except Exception:            # the payments tables are missing (a module test database): nothing was paid online
        return None


def cancel_open_attempts(db: Session, purchase_type: str, purchase_id) -> int:
    from app.models.payment_model import Payment

    try:
        with db.begin_nested():
            rows = db.query(Payment).filter(Payment.purchase_type == purchase_type, Payment.purchase_id == str(purchase_id), Payment.status.in_(OPEN)).all()
            for payment in rows:
                payment.status, payment.cancelled_at = "cancelled", datetime.utcnow()
        db.commit()
        return len(rows)
    except Exception:
        db.rollback()
        return 0


def settle_approved_refund(db: Session, purchase_type: str, order, *, reason: str) -> dict | None:
    """The business approved a refund of this order: sends it through the shared Refund service when it was paid online.

    Returns {refund_id, status, amount, currency}, or None when nothing was paid online (the business refunds the customer directly).
    Raises 502 REFUND_FAILED when the gateway refused it, so the caller leaves the order as it was and the approval can be repeated.
    """
    from fastapi import HTTPException

    result = refund_purchase(db, purchase_type, order.id, reason=reason)
    if result is not None and result["status"] == "failed":
        raise HTTPException(status_code=502, detail={
            "code": "REFUND_FAILED", "refund_id": result["refund_id"],
            "message": "The payment gateway did not accept the refund, so the order was not changed. Try again, or retry the refund from the payments module"})
    return result


def _most(payment) -> Decimal:
    from app.services import service_fee

    return service_fee.refundable_total(payment)


def refund_purchase(db: Session, purchase_type: str, purchase_id, *, reason: str, amount: Decimal | None = None) -> dict | None:
    """Sends the refund of an online payment. Returns {refund_id, status, amount, currency}, or None when nothing was paid online."""
    from app.models.payment_model import Refund
    from app.services import currency_service, payment_notifications, refund_service
    from app.utils.money import quantize

    cancel_open_attempts(db, purchase_type, purchase_id)
    try:
        payment = paid_online(db, purchase_type, purchase_id)
        if payment is None:
            return None
        left = refund_service.refundable(db, payment)
        if amount is not None:                          # a refundable service fee goes back in the same share as the price
            from app.services import service_fee

            amount = service_fee.refund_with_fee(payment, Decimal(str(amount)), service_fee.items_total(payment))
            amount = quantize(amount, currency_service.decimals_for(db, payment.charge_currency))
        value = min(Decimal(str(amount)), left) if amount is not None else left
        if value <= 0:
            return None
        now = datetime.utcnow()
        refund = Refund(payment_id=payment.id, tenant_id=payment.tenant_id, requested_by=None, requested_by_role="system", amount=value,
                        currency=payment.charge_currency, refund_type="full" if value >= _most(payment) else "partial",
                        reason=reason[:500], status="approved", destination="original", approved_at=now, decided_at=now, decided_by="system",
                        sla_due_at=now + timedelta(hours=settings.REFUND_SLA_HOURS))
        db.add(refund)
        db.commit()
        payment_notifications.notify_refund(refund.id, "approved")             # the customer: refund initiated
        refund_service.process(db, refund)
        db.refresh(refund)
        return {"refund_id": str(refund.id), "status": refund.status, "amount": format(value, "f"), "currency": refund.currency}
    except Exception:
        db.rollback()
        logger.exception("could not refund %s %s", purchase_type, purchase_id)
        return {"refund_id": None, "status": "failed", "amount": None, "currency": None}
