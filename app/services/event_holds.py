"""Paid Event checkout: the unpaid order, the seat it holds, and what payment does to it (docs/event-paid-checkout.md).

With EVENT_CHECKOUT_REQUIRES_PAYMENT on, an online (not `merchant`) checkout with something to pay creates

    order          status "pending",          payment_status "pending"
    registration   status "pending_payment",  no QR code

The registration holds a seat (it counts toward the capacity) but is not an attendee: no QR, check-in, meeting link or invitation.
A verified payment (POST /payments/{id}/verify or the gateway's webhook) confirms both. Unpaid after EVENT_PAYMENT_HOLD_MINUTES,
both become "expired" and the seat is free again, unless a payment for the order is still in flight.

EventOrder has no registration column. The two rows are written together, so they are paired by event, participant email and
creation time. Expiry runs lazily (checkout, registration, the payment itself) and in the scheduled finance jobs.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.event_aux_models import EventOrder, EventRegistration, EventWaitlist

logger = logging.getLogger(__name__)

PENDING = "pending_payment"
EXPIRED = "expired"
UNPAID = (PENDING, EXPIRED)                              # registrations that are not (yet) attendees
SEAT_STATUSES = ("confirmed", "attended", PENDING)       # registrations that take up capacity
# A payment in one of these may still be, or already is, money: its order is never expired or replaced.
HOLDING_PAYMENTS = ("processing", "authorized", "review", "succeeded", "partially_refunded")
_WRITTEN_TOGETHER = timedelta(minutes=5)


def hold_minutes() -> int:
    return max(int(settings.EVENT_PAYMENT_HOLD_MINUTES or 0), 1)


def enabled() -> bool:
    return bool(settings.EVENT_CHECKOUT_REQUIRES_PAYMENT)


def required(payment_provider: str | None, total: Decimal) -> bool:
    """Whether this checkout must be paid online before anyone is registered. `merchant` = the business collects the money itself."""
    return enabled() and total > 0 and (payment_provider or "marketplace").strip().lower() != "merchant"


def _email(value: str | None) -> str:
    return (value or "").strip().lower()


def registration_of(db: Session, order, statuses: tuple[str, ...] = UNPAID):
    """The unpaid registration written with this order."""
    if order.created_at is None:
        return None
    return (db.query(EventRegistration)
            .filter(EventRegistration.event_id == order.event_id, sa.func.lower(EventRegistration.participant_email) == _email(order.participant_email),
                    EventRegistration.status.in_(statuses), EventRegistration.created_at >= order.created_at,
                    EventRegistration.created_at <= order.created_at + _WRITTEN_TOGETHER)
            .order_by(EventRegistration.created_at.asc()).first())


def order_of(db: Session, registration):
    """The unpaid order a pending registration is holding a seat for."""
    return (db.query(EventOrder)
            .filter(EventOrder.event_id == registration.event_id, sa.func.lower(EventOrder.participant_email) == _email(registration.participant_email),
                    EventOrder.status == "pending", EventOrder.created_at <= registration.created_at)
            .order_by(EventOrder.created_at.desc()).first())


def current(db: Session, event_id, email: str):
    """(order, registration) of the participant's live hold on this event, or None."""
    reg = (db.query(EventRegistration)
           .filter(EventRegistration.event_id == event_id, sa.func.lower(EventRegistration.participant_email) == _email(email),
                   EventRegistration.status == PENDING)
           .order_by(EventRegistration.created_at.desc()).first())
    if reg is None:
        return None
    order = order_of(db, reg)
    return (order, reg) if order is not None else None


def payment_in_flight(db: Session, order) -> bool:
    from app.models.payment_model import Payment

    try:
        with db.begin_nested():                 # a database without the payments tables must not spoil the caller's transaction
            found = db.query(Payment.id).filter(Payment.purchase_type == "event_order", Payment.purchase_id == str(order.id),
                                                Payment.status.in_(HOLDING_PAYMENTS)).first()
    except Exception:
        logger.debug("payments could not be read for event holds", exc_info=True)
        return False
    return found is not None


def same_purchase(order, registration, *, ticket_type_id, quantity, amount, currency, meals, accommodation) -> bool:
    """Whether a repeated checkout asks for exactly what is already held."""
    return ((order.ticket_type_id or None) == (ticket_type_id or None) and str(order.quantity) == str(quantity)
            and str(order.amount) == str(amount) and order.currency == currency
            and sorted(registration.meal_selections or []) == sorted(meals)
            and sorted(registration.accommodation_selections or []) == sorted(accommodation))


def release(db: Session, order, registration, status: str, *, offer: str = "expired") -> None:
    """Closes a hold as `expired` or `cancelled`. A redeemed waitlist offer becomes `offer`. The caller commits."""
    order.status, order.payment_status = status, status
    registration.status = status
    for entry in db.query(EventWaitlist).filter(EventWaitlist.registration_id == registration.id, EventWaitlist.status == "promoted").all():
        entry.status, entry.registration_id = offer, None
    db.flush()


def expire_stale(db: Session, event_id=None, *, now: datetime | None = None) -> int:
    """Releases holds that were not paid in time. Commits when anything expired. Returns how many orders expired."""
    cutoff = (now or datetime.utcnow()) - timedelta(minutes=hold_minutes())
    query = db.query(EventOrder).filter(EventOrder.status == "pending", EventOrder.payment_status.in_(("pending", "failed")),
                                        EventOrder.created_at <= cutoff)
    if event_id is not None:
        query = query.filter(EventOrder.event_id == event_id)
    events, count = set(), 0
    for order in query.all():
        registration = registration_of(db, order, (PENDING,))
        if registration is None or payment_in_flight(db, order):
            continue
        release(db, order, registration, EXPIRED)
        events.add(order.event_id)
        count += 1
    if not count:
        return 0
    db.commit()
    from app.services.event_service import _try_promote_from_waitlist

    for eid in events:
        try:
            _try_promote_from_waitlist(db, eid)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("waitlist promotion after expired event holds failed for %s", eid)
    return count


def _no_seat(db: Session, event, order, registration) -> str | None:
    """For money that arrived after the hold ran out: why the seat cannot be given back, or None."""
    from fastapi import HTTPException

    from app.services.event_option_pricing_service import assert_capacity_available, resolve_priced_selections
    from app.services.event_service import _capacity_limit, _resolve_ticket, _seats_taken, _to_int

    quantity = max(_to_int(order.quantity, 1), 1)
    capacity = _capacity_limit(event.capacity)
    if capacity is not None and _seats_taken(db, event.id) + quantity > capacity:
        return "the seat hold ran out and the event is full"
    ticket = _resolve_ticket(event, order.ticket_type_id, db) or {}
    capacity = _capacity_limit(ticket.get("capacity"))
    if capacity is not None and _seats_taken(db, event.id, order.ticket_type_id) + quantity > capacity:
        return "the seat hold ran out and the ticket type is sold out"
    try:
        priced = resolve_priced_selections(event, meal_selections=registration.meal_selections,
                                           accommodation_selections=registration.accommodation_selections, ticket_currency=None)
        assert_capacity_available(db, event, priced)
    except HTTPException as exc:
        return f"the seat hold ran out and a selected option is no longer available: {exc.detail}"
    return None


def confirm_paid(db: Session, order) -> tuple[str | None, bool]:
    """A verified payment for an event order. Returns (why it could not be fulfilled or None, whether a held registration was confirmed)."""
    from app.models.event_model import Event

    if order.status in ("cancelled", "refunded", "refund_requested"):
        return f"the event order is {order.status}", False
    registration = registration_of(db, order)
    if registration is None:
        if order.status == EXPIRED:
            return "the seat hold ran out before the payment", False
        order.payment_status, order.payment_provider = "confirmed", "marketplace"      # an order that never held a seat this way
        return None, False
    event = db.query(Event).filter(Event.id == order.event_id).with_for_update().first()
    problem = None
    if event is None or event.status != "published":
        problem = f"the event is {event.status if event is not None else 'gone'}"
    elif db.query(EventRegistration.id).filter(
            EventRegistration.event_id == order.event_id, sa.func.lower(EventRegistration.participant_email) == _email(order.participant_email),
            EventRegistration.status.in_(("confirmed", "attended"))).first() is not None:
        problem = "the participant is already registered"
    elif registration.status == EXPIRED:
        problem = _no_seat(db, event, order, registration)
    if problem:
        if registration.status == PENDING:
            release(db, order, registration, "cancelled")
        return problem, False
    registration.status = "confirmed"
    registration.qr_code = registration.qr_code or str(uuid.uuid4())[:12].upper()
    order.status, order.payment_status, order.payment_provider = "confirmed", "confirmed", "marketplace"
    db.flush()
    return None, True
