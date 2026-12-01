"""Paid training checkout: the seat hold, its expiry, and the payment / invoice behind each order and enrolment.

A paid checkout (TRAINING_CHECKOUT_REQUIRES_PAYMENT on, amount > 0) creates the order with status "pending" and the enrolment with
status "pending_payment". The enrolment holds a seat (it counts toward the capacity) until order.hold_expires_at,
TRAINING_PAYMENT_HOLD_MINUTES after the checkout. When the hold runs out without a payment:

    order       status "expired", payment_status "expired"
    enrolment   status "expired" (no longer counts toward the capacity, so the seat is free again; the waitlist is promoted)

A hold is not expired while a payment for the order is in flight at the gateway (processing, authorized or in review). If a payment
still succeeds after the hold ran out, the seat is given back when the training still has room, otherwise the payment is flagged for a
refund (payment_payables._confirm_training_order).

An approval-required training is different: its enrolment stays "pending_approval" (the approval holds the seat), so its order has no
hold_expires_at.

Expiry runs lazily (checkout, enrolment, the payment itself, the managers' lists) and in the scheduled finance jobs.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings

logger = logging.getLogger(__name__)

IN_FLIGHT = ("processing", "authorized", "review")
WAITING = ("pending", "failed")


def _now() -> datetime:
    return datetime.utcnow()


def hold_minutes() -> int:
    return max(int(settings.TRAINING_PAYMENT_HOLD_MINUTES or 0), 1)


def new_hold(now: datetime | None = None) -> datetime:
    return (now or _now()) + timedelta(minutes=hold_minutes())


def iso_utc(value: datetime | None) -> str | None:
    """ISO-8601 in UTC with a Z (stored times are naive UTC)."""
    return value.replace(microsecond=0).isoformat() + "Z" if value is not None else None


def enrolment_of(db: Session, order):
    """The enrolment an order paid for: the stored link, else (orders from before the link) the participant's latest enrolment."""
    from app.models.training_model import TrainingEnrolment

    if getattr(order, "enrolment_id", None):
        row = db.get(TrainingEnrolment, order.enrolment_id)
        if row is not None:
            return row
    return (db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == order.training_id,
                                               func.lower(TrainingEnrolment.participant_email) == (order.participant_email or "").strip().lower())
            .order_by(TrainingEnrolment.created_at.desc()).first())


def _in_flight(db: Session, order_ids: list[str]) -> set[str]:
    from app.models.payment_model import Payment

    if not order_ids:
        return set()
    try:
        with db.begin_nested():                 # a database without the payments tables must not spoil the caller's transaction
            rows = db.query(Payment.purchase_id).filter(Payment.purchase_type == "training_order", Payment.purchase_id.in_(order_ids),
                                                        Payment.status.in_(IN_FLIGHT)).all()
    except Exception:
        logger.debug("payments could not be read for training holds", exc_info=True)
        return set()
    return {r[0] for r in rows}


def expire_stale(db: Session, training_id: UUID | None = None, *, now: datetime | None = None, access_token: str | None = None) -> int:
    """Releases the seats of paid checkouts whose hold ran out. Commits when anything expired. Returns how many orders expired."""
    from app.models.training_model import TrainingOrder

    now = now or _now()
    q = db.query(TrainingOrder).filter(TrainingOrder.status == "pending", TrainingOrder.payment_status.in_(WAITING),
                                       TrainingOrder.hold_expires_at.isnot(None), TrainingOrder.hold_expires_at <= now)
    if training_id is not None:
        q = q.filter(TrainingOrder.training_id == training_id)
    orders = q.all()
    if not orders:
        return 0
    busy = _in_flight(db, [str(o.id) for o in orders])
    trainings, count = set(), 0
    for order in orders:
        if str(order.id) in busy:
            continue
        order.status, order.payment_status = "expired", "expired"
        enrolment = enrolment_of(db, order)
        if enrolment is not None and enrolment.status == "pending_payment":
            enrolment.status = "expired"
        trainings.add(order.training_id)
        count += 1
    if not count:
        return 0
    db.commit()
    from app.services.training_service import _promote_waitlist

    for tid in trainings:
        try:
            _promote_waitlist(db, tid, access_token)
        except Exception:
            logger.exception("waitlist promotion after expired training holds failed for %s", tid)
    return count


def seat_free(db: Session, training) -> bool:
    from app.models.training_model import TrainingEnrolment
    from app.services.training_service import ENROLMENT_CAPACITY_STATUSES

    try:
        cap = int(training.capacity) if training is not None and training.capacity else None
    except (TypeError, ValueError):
        cap = None
    if cap is None:
        return True
    taken = db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == training.id, TrainingEnrolment.status.in_(ENROLMENT_CAPACITY_STATUSES)).count()
    return taken < cap


def payment_links(db: Session, order_ids: list[str]) -> dict[str, tuple[str | None, str | None]]:
    """order id -> (payment_id, invoice_id). The successful payment when there is one, else the latest attempt; its invoice if issued."""
    from app.models.payment_model import Invoice, Payment

    if not order_ids:
        return {}
    try:
        with db.begin_nested():                 # a database without the payments tables: no links, never an error
            payments = (db.query(Payment).filter(Payment.purchase_type == "training_order", Payment.purchase_id.in_(order_ids))
                        .order_by(Payment.created_at.desc()).all())
    except Exception:
        logger.debug("payments could not be read for training orders", exc_info=True)
        return {}
    chosen: dict[str, object] = {}
    for p in payments:
        current = chosen.get(p.purchase_id)
        paid = p.status in ("succeeded", "partially_refunded", "refunded")
        if current is None or (paid and current.status not in ("succeeded", "partially_refunded", "refunded")):
            chosen[p.purchase_id] = p
    invoices = {}
    if chosen:
        for inv in (db.query(Invoice).filter(Invoice.payment_id.in_([p.id for p in chosen.values()]), Invoice.doc_type == "invoice")
                    .order_by(Invoice.issued_at.asc()).all()):
            invoices.setdefault(inv.payment_id, inv.id)
    return {oid: (str(p.id), str(invoices[p.id]) if p.id in invoices else None) for oid, p in chosen.items()}


def order_view(order, link: tuple[str | None, str | None] | None = None) -> dict:
    """Every stored field of the order (as before), plus enrolment_id, hold_expires_at, payment_id and invoice_id."""
    out = {c.name: getattr(order, c.name) for c in order.__table__.columns}
    for key in ("id", "training_id", "enrolment_id"):
        out[key] = str(out[key]) if out.get(key) else None
    out["created_at"] = order.created_at.isoformat() if order.created_at else None
    out["hold_expires_at"] = iso_utc(order.hold_expires_at) if order.status == "pending" else None
    out["payment_id"], out["invoice_id"] = link or (None, None)
    return out


def orders_for(db: Session, training_id: UUID) -> list[dict]:
    from app.models.training_model import TrainingOrder

    expire_stale(db, training_id)
    rows = db.query(TrainingOrder).filter(TrainingOrder.training_id == training_id).order_by(TrainingOrder.created_at.desc()).all()
    links = payment_links(db, [str(r.id) for r in rows])
    return [order_view(r, links.get(str(r.id))) for r in rows]


def enrolment_extras(db: Session, training_id: UUID, enrolments: list) -> dict:
    """enrolment id -> {payment_id, invoice_id, hold_expires_at, order_id}: from the order that paid (or is paying) for it."""
    from app.models.training_model import TrainingOrder

    orders = db.query(TrainingOrder).filter(TrainingOrder.training_id == training_id).order_by(TrainingOrder.created_at.desc()).all()
    links = payment_links(db, [str(o.id) for o in orders])
    by_enrolment, by_email = {}, {}
    for o in orders:                                    # newest first: the first one seen wins
        if o.enrolment_id is not None:
            by_enrolment.setdefault(o.enrolment_id, o)
        else:
            by_email.setdefault((o.participant_email or "").strip().lower(), o)
    out = {}
    for e in enrolments:
        order = by_enrolment.get(e.id)
        if order is None and e.status not in ("expired",):
            candidate = by_email.get((e.participant_email or "").strip().lower())
            same_checkout = candidate is not None and candidate.created_at and e.created_at and abs(candidate.created_at - e.created_at) <= timedelta(minutes=5)
            order = candidate if same_checkout else None
        payment_id, invoice_id = links.get(str(order.id), (None, None)) if order is not None else (None, None)
        out[e.id] = {"order_id": str(order.id) if order is not None else None, "payment_id": payment_id, "invoice_id": invoice_id,
                     "hold_expires_at": iso_utc(order.hold_expires_at) if order is not None and e.status == "pending_payment" and order.status == "pending" else None}
    return out
