"""Cancelled purchases in Transactions and Invoices (docs/cancelled-purchases-in-history.md).

Nothing here is written to the database. A payment keeps its stored status (money that was taken stays `succeeded`, so refunds,
settlements and finance reports are unaffected); what GET /payments and GET /invoices *show* follows the purchase.

A purchase that was cancelled without ever having a payment (a free registration, a checkout that records the order without taking
money) has no payment row. The customer's own history lists it as a read-only entry with `record_type = "cancelled_purchase"`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.models.cart_model import Order
from app.models.event_aux_models import EventOrder, EventRegistration
from app.models.payment_model import Payment, Refund
from app.models.service_booking_model import ServiceBooking
from app.models.training_model import Training, TrainingEnrolment, TrainingOrder
from app.utils.money import to_decimal

CANCELLED = "cancelled"
REPLACED_CHECKOUT = "Replaced by a new checkout"      # cart_service: an unpaid order the customer checked out again; not a cancellation to show
REFUND_UNDER_WAY = ("approved", "processing")
NOT_REFUNDED_LABEL = "Cancelled (paid, not refunded)"
_WRITTEN_TOGETHER = timedelta(minutes=5)              # an order and its registration / enrolment are saved in the same checkout
_ALL = 100_000


@dataclass(frozen=True)
class Cancellation:
    at: datetime | None = None
    reason: str | None = None


@dataclass(frozen=True)
class State:
    """What to show for one payment."""
    status: str
    status_label: str
    cancellation: Cancellation | None
    refund_status: str | None            # processing | completed
    refund_pending: Decimal


def _uuid(value) -> UUID | None:
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        return None


def _email(value: str | None) -> str:
    return (value or "").strip().lower()


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _closest(rows, when: datetime | None):
    """The row written together with `when`, or None."""
    if when is None:
        return None
    near = [r for r in rows if r.created_at is not None and abs(r.created_at - when) <= _WRITTEN_TOGETHER]
    return min(near, key=lambda r: abs(r.created_at - when), default=None)


def _by_person(db: Session, model, parent_column, orders) -> dict[tuple, list]:
    """Registrations / enrolments of the orders' (event or training, e-mail) pairs."""
    if not orders:
        return {}
    key = parent_column.key
    rows = db.query(model).filter(parent_column.in_({getattr(o, key) for o in orders}),
                                  func.lower(model.participant_email).in_({_email(o.participant_email) for o in orders})).all()
    out: dict[tuple, list] = {}
    for row in rows:
        out.setdefault((getattr(row, key), _email(row.participant_email)), []).append(row)
    return out


def cancellations(db: Session, purchases: set[tuple[str, str]]) -> dict[tuple[str, str], Cancellation]:
    """Which of these (purchase_type, purchase_id) pairs are cancelled."""
    ids: dict[str, set[UUID]] = {}
    for kind, purchase_id in purchases:
        value = _uuid(purchase_id)
        if value is not None:
            ids.setdefault(kind, set()).add(value)
    out: dict[tuple[str, str], Cancellation] = {}

    def add(kind, row_id, at=None, reason=None):
        out[(kind, str(row_id))] = Cancellation(at, reason)

    if ids.get("cart_order"):
        for order in db.query(Order).filter(Order.id.in_(ids["cart_order"])).all():
            if order.status == CANCELLED or (order.status == "refunded" and order.cancelled_at is not None):
                add("cart_order", order.id, order.cancelled_at, order.cancel_reason)
    if ids.get("service_order"):
        for booking in db.query(ServiceBooking).filter(ServiceBooking.id.in_(ids["service_order"])).all():
            if booking.status == CANCELLED:
                add("service_order", booking.id, booking.cancelled_at, booking.cancel_reason)
    if ids.get("event_order"):
        orders = db.query(EventOrder).filter(EventOrder.id.in_(ids["event_order"])).all()
        regs = _by_person(db, EventRegistration, EventRegistration.event_id, orders)
        for order in orders:
            reg = _closest(regs.get((order.event_id, _email(order.participant_email)), []), order.created_at)
            if reg is not None and reg.status == CANCELLED:
                add("event_order", order.id, reg.cancelled_at, reg.cancel_reason)
            elif order.status == CANCELLED:
                add("event_order", order.id, None, order.refund_reason)
    if ids.get("training_order"):
        orders = db.query(TrainingOrder).filter(TrainingOrder.id.in_(ids["training_order"])).all()
        enrolments = _by_person(db, TrainingEnrolment, TrainingEnrolment.training_id, orders)
        for order in orders:
            mine = enrolments.get((order.training_id, _email(order.participant_email)), [])
            linked = next((e for e in mine if e.id == order.enrolment_id), None) or _closest(mine, order.created_at)
            if linked is not None and linked.status == CANCELLED:
                add("training_order", order.id, linked.cancelled_at, linked.cancel_reason)
            elif order.status == CANCELLED:
                add("training_order", order.id)
    return out


def states(db: Session, payments: list[Payment]) -> dict[UUID, State]:
    """What each payment shows: its stored status, unless the purchase was cancelled."""
    from app.services import payment_service, service_fee

    if not payments:
        return {}
    cancelled = cancellations(db, {(p.purchase_type, p.purchase_id) for p in payments})
    under_way: dict[UUID, Decimal] = {}
    for refund in db.query(Refund).filter(Refund.payment_id.in_([p.id for p in payments]), Refund.status.in_(REFUND_UNDER_WAY)).all():
        under_way[refund.payment_id] = under_way.get(refund.payment_id, Decimal(0)) + to_decimal(refund.amount)

    out = {}
    for p in payments:
        cancellation = cancelled.get((p.purchase_type, p.purchase_id))
        pending, refunded = under_way.get(p.id, Decimal(0)), to_decimal(p.refunded_amount)
        refund_status = "processing" if pending > 0 else "completed" if refunded > 0 else None
        status, label = p.status, payment_service.STATUS_LABELS.get(p.status, p.status)
        if cancellation is not None:
            if pending > 0:
                status = "refunded" if refunded + pending >= service_fee.refundable_total(p) else "partially_refunded"
                label = "Refund in progress"
            elif p.status == "succeeded":
                status, label = CANCELLED, NOT_REFUNDED_LABEL
            elif p.status in ("created", "requires_action", "authorized"):
                status, label = CANCELLED, payment_service.STATUS_LABELS[CANCELLED]
        out[p.id] = State(status, label, cancellation, refund_status, pending)
    return out


# ---------------------------------------------------------------- cancelled purchases that never had a payment

def _mine(model, actor):
    """Rows of this customer: by user id, else (rows without one) by e-mail."""
    own = model.user_id == actor.user_uuid
    return or_(own, and_(model.user_id.is_(None), func.lower(model.participant_email) == _email(actor.email))) if actor.email else own


def _found(db: Session, actor) -> list[dict]:
    out: list[dict] = []
    own = ServiceBooking.customer_user_id == actor.user_uuid
    if actor.email:
        own = or_(own, and_(ServiceBooking.customer_user_id.is_(None), func.lower(ServiceBooking.customer_email) == _email(actor.email)))
    for b in db.query(ServiceBooking).filter(ServiceBooking.status == CANCELLED, own).all():
        name = getattr(b.service, "service_name", None) or "Service"
        out.append(dict(kind="service_order", id=b.id, tenant_id=b.tenant_id, created_at=b.created_at, at=b.cancelled_at, reason=b.cancel_reason,
                        amount=b.amount, currency=b.currency, title=f"{name} ({b.reference or str(b.id)[:8]})", category="service", name=b.customer_name))

    for o in db.query(Order).filter(Order.status == CANCELLED, Order.user_id == actor.user_uuid).all():
        if o.cancel_reason == REPLACED_CHECKOUT:
            continue
        title = ", ".join(i.product_name for i in o.items if i.product_name) or "Order"
        out.append(dict(kind="cart_order", id=o.id, tenant_id=o.tenant_id, created_at=o.created_at, at=o.cancelled_at, reason=o.cancel_reason,
                        amount=o.total, currency=o.currency, title=title, category="product", name=o.shipping_full_name))

    regs = db.query(EventRegistration).filter(EventRegistration.status == CANCELLED, EventRegistration.cancelled_at.isnot(None),
                                              _mine(EventRegistration, actor)).all()
    orders: dict[tuple, list] = {}
    if regs:
        for o in db.query(EventOrder).filter(EventOrder.event_id.in_({r.event_id for r in regs}),
                                             func.lower(EventOrder.participant_email).in_({_email(r.participant_email) for r in regs})).all():
            orders.setdefault((o.event_id, _email(o.participant_email)), []).append(o)
    from app.models.event_model import Event

    events = {e.id: e for e in db.query(Event).filter(Event.id.in_({r.event_id for r in regs})).all()} if regs else {}
    for r in regs:
        event = events.get(r.event_id)
        order = _closest(orders.get((r.event_id, _email(r.participant_email)), []), r.created_at)
        out.append(dict(kind="event_order" if order else "event_registration", id=order.id if order else r.id, tenant_id=getattr(event, "tenant_id", None),
                        created_at=r.created_at, at=r.cancelled_at, reason=r.cancel_reason, amount=order.amount if order else 0,
                        currency=(order.currency if order else None) or getattr(event, "currency", None),
                        title=getattr(event, "title", None) or "Event registration", category="event", name=r.participant_name))

    enrolments = db.query(TrainingEnrolment).filter(TrainingEnrolment.status == CANCELLED, TrainingEnrolment.cancelled_at.isnot(None),
                                                    _mine(TrainingEnrolment, actor)).all()
    paid_for: dict[tuple, list] = {}
    if enrolments:
        for o in db.query(TrainingOrder).filter(TrainingOrder.training_id.in_({e.training_id for e in enrolments}),
                                                func.lower(TrainingOrder.participant_email).in_({_email(e.participant_email) for e in enrolments})).all():
            paid_for.setdefault((o.training_id, _email(o.participant_email)), []).append(o)
    trainings = {t.id: t for t in db.query(Training).filter(Training.id.in_({e.training_id for e in enrolments})).all()} if enrolments else {}
    for e in enrolments:
        training = trainings.get(e.training_id)
        candidates = paid_for.get((e.training_id, _email(e.participant_email)), [])
        order = next((o for o in candidates if o.enrolment_id == e.id), None) or _closest([o for o in candidates if o.enrolment_id is None], e.created_at)
        out.append(dict(kind="training_order" if order else "training_enrolment", id=order.id if order else e.id, tenant_id=getattr(training, "tenant_id", None),
                        created_at=e.created_at, at=e.cancelled_at, reason=e.cancel_reason, amount=order.amount if order else 0,
                        currency=(order.currency if order else None) or getattr(training, "currency", None),
                        title=getattr(training, "title", None) or "Training enrolment", category="training", name=e.participant_name))
    return out


def unpaid_cancellations(db: Session, actor) -> list:
    """The customer's cancelled purchases that have no payment to show them, as payment-shaped entries."""
    from app.schemas.payment_schema import PaymentLineOut, PaymentResponse
    from app.services import currency_service, payment_service
    from app.services.payment_view import _q

    found = _found(db, actor)
    if not found:
        return []
    listed = set()                  # purchases a payment already stands for: any that took money, or any attempt of this customer
    for p in db.query(Payment).filter(Payment.purchase_id.in_({str(f["id"]) for f in found})).all():
        if p.status in payment_service.PAID or p.customer_user_id == actor.user_uuid:
            listed.add((p.purchase_type, p.purchase_id))
    out = []
    for f in found:
        kind, purchase_id = f["kind"], str(f["id"])
        if (kind, purchase_id) in listed:
            continue
        currency = (f["currency"] or currency_service.base_currency()).upper()
        amount, zero = _q(db, to_decimal(f["amount"], Decimal(0)), currency), _q(db, Decimal(0), currency)
        out.append(PaymentResponse(
            id=uuid5(NAMESPACE_URL, f"cancelled:{kind}:{purchase_id}"), record_type="cancelled_purchase", status=CANCELLED, status_label="Cancelled",
            payment_status="no_payment_record", purchase_status=CANCELLED, purchase_cancelled_at=f["at"], cancel_reason=f["reason"],
            purchase_type=kind, purchase_id=purchase_id, attempt_no=0, tenant_id=f["tenant_id"], customer_user_id=actor.user_uuid,
            customer_email=actor.email, customer_name=f["name"], provider="none", capture_method="automatic",
            item_currency=currency, subtotal_amount=amount, tax_amount=zero, total_amount=amount,
            charge_currency=currency, charge_subtotal=amount, charge_tax=zero, charge_total=amount, exchange_rate=Decimal(1),
            base_currency=currency, base_total=amount, refunded_amount=zero, refundable_amount=zero,
            lines=[PaymentLineOut(ref="1", description=f["title"], category=f["category"], quantity=1, unit_amount=amount, net_amount=amount, tax_amount=zero,
                                  gross_amount=amount, charge_net_amount=amount, charge_tax_amount=zero, charge_gross_amount=amount)],
            cancelled_at=f["at"], created_at=f["created_at"], updated_at=f["at"], actions=[],
        ))
    return out


def customer_history(db: Session, actor, *, status: str | None, currency: str | None, purchase_type: str | None, purchase_id: str | None,
                     date_from: datetime | None, date_to: datetime | None, paid_only: bool, page: int, page_size: int) -> tuple[list, int]:
    """A customer's Transactions, newest first: payment rows and never-paid cancelled purchases. A row is a `Payment` or a finished
    `PaymentResponse`; `status` filters on what is shown."""
    from app.services import payment_service

    extra = [] if paid_only else [
        e for e in unpaid_cancellations(db, actor)
        if (status in (None, "", CANCELLED)) and (not currency or e.charge_currency == currency.upper())
        and (not purchase_type or e.purchase_type == purchase_type) and (not purchase_id or e.purchase_id == purchase_id)
        and (not date_from or e.created_at >= _naive_utc(date_from)) and (not date_to or e.created_at <= _naive_utc(date_to))
    ]
    rows, total = payment_service.list_payments(db, actor, currency=currency, purchase_type=purchase_type, purchase_id=purchase_id, date_from=date_from,
                                                date_to=date_to, paid_only=paid_only, page=1, page_size=_ALL if status else page * page_size)
    if status:
        shown = states(db, rows)
        rows = [p for p in rows if shown[p.id].status == status]
        total = len(rows)
    merged = sorted([*rows, *extra], key=lambda item: str(item.id))
    merged.sort(key=lambda item: item.created_at, reverse=True)
    return merged[(page - 1) * page_size: page * page_size], total + len(extra)
