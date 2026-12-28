"""What can be paid for, and what happens to it when it is paid or refunded.

A payment never trusts an amount from the client. It names *what* is being bought and this module reads the price from the
order itself:

    cart_order   a shop order (orders / order_items), paid by the customer who placed it; the order is confirmed when paid
    event_order  an event registration order, paid by the registrant (matched by e-mail); only orders still `pending` or `failed`
    custom       a payment a merchant (or the platform) asks one customer to make: the caller sends the lines and names the customer

Each kind says who may pay, the lines (price per unit, quantity, kind of item for tax), the merchant to be paid, and where the
customer is (for tax). `on_paid` and `on_refunded` then update the order.
"""
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.utils.money import to_decimal

logger = logging.getLogger(__name__)

PURCHASE_TYPES = ("cart_order", "event_order", "service_order", "training_order", "custom", "subscription_cycle", "provider_verification")


@dataclass
class PayLine:
    description: str
    unit_amount: Decimal
    quantity: int = 1
    category: str = "service"
    tax_class: str | None = None      # a product's own tax class. A tax rule whose applies_to is this class replaces the category rule for the line
    item_type: str | None = None      # "product" | "service" with item_id: whose commission override applies
    item_id: UUID | None = None


def clean_tax_class(value) -> str | None:
    text = " ".join(str(value or "").split()).lower()
    return text or None


@dataclass
class Payable:
    purchase_type: str
    purchase_id: str
    tenant_id: UUID | None
    payer_user_id: UUID | None
    payer_email: str | None
    currency: str
    lines: list[PayLine]
    description: str = ""
    prices_include_tax: bool = False
    country: str | None = None
    state: str | None = None
    extra: dict = field(default_factory=dict)
    payer_name: str | None = None      # who is paying, as the purchase itself names them (shipping name, booking customer, participant)


def iso_country(value: str | None) -> str | None:
    """A two-letter code from a code or a country name ('India' -> IN); None when it cannot be told."""
    text = (value or "").strip()
    if not text:
        return None
    if len(text) == 2 and text.isalpha():
        return text.upper()
    try:
        import pycountry

        found = pycountry.countries.get(name=text) or pycountry.countries.get(common_name=text)
        if found is None:
            matches = pycountry.countries.search_fuzzy(text)
            found = matches[0] if matches else None
        return found.alpha_2 if found else None
    except Exception:
        return None


def business_place(db: Session, location_id=None, enterprise_id=None) -> tuple[str | None, str | None]:
    """(country, state) of where the business sells from: the listing's own location, else the business's first location with a country."""
    from app.models.location_model import EnterpriseLocation

    row = db.get(EnterpriseLocation, location_id) if location_id else None
    if (row is None or not row.country) and enterprise_id:
        row = (db.query(EnterpriseLocation).filter(EnterpriseLocation.enterprise_id == enterprise_id, EnterpriseLocation.country.isnot(None))
               .order_by(EnterpriseLocation.created_at.asc() if hasattr(EnterpriseLocation, "created_at") else EnterpriseLocation.id).first())
    if row is None:
        return None, None
    return iso_country(row.country), getattr(row, "state", None)


def _forbidden() -> HTTPException:
    return HTTPException(status_code=403, detail="This is not your order")


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"{what} not found")


# ---------------------------------------------------------------- resolve

def resolve(db: Session, actor, body) -> Payable:
    if body.purchase_type == "subscription_cycle":
        from app.services.billing_subscriptions import payable
        return payable(db, actor, body.purchase_id)
    if body.purchase_type == "provider_verification":
        from app.services.provider_verification_fee import payable as verification_fee
        return verification_fee(db, actor, body.purchase_id)
    if body.purchase_type == "cart_order":
        return _cart_order(db, actor, body)
    if body.purchase_type == "event_order":
        return _event_order(db, actor, body)
    if body.purchase_type == "service_order":
        return _service_order(db, actor, body)
    if body.purchase_type == "training_order":
        return _training_order(db, actor, body)
    if body.purchase_type == "custom":
        return _custom(db, actor, body)
    raise HTTPException(status_code=422, detail=f"purchase_type must be one of: {', '.join(PURCHASE_TYPES)}")


def _uuid(value, what: str) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail=f"{what} is not a valid id")


def _currency(*candidates) -> str:
    """The first currency the order or its listing has; else the platform base currency (never a hard-coded one). Whether that currency
    is enabled is checked when the payment is priced (build_pricing)."""
    from app.services import currency_service

    for code in candidates:
        if code and str(code).strip():
            return str(code).strip().upper()
    return currency_service.base_currency()


def _cart_order(db: Session, actor, body) -> Payable:
    from app.models.cart_model import Order

    order = db.query(Order).filter(Order.id == _uuid(body.purchase_id, "purchase_id"), Order.is_deleted.is_(False)).with_for_update().first()
    if order is None:
        raise _not_found("Order")
    if str(order.user_id) != actor.id and not actor.is_super_admin:
        raise _forbidden()
    if order.status != "pending":
        raise HTTPException(status_code=409, detail=f"This order is {order.status}, so it cannot be paid")
    lines = [PayLine(i.product_name, to_decimal(i.unit_price), int(i.quantity), "product", clean_tax_class(getattr(i.product, "tax_class", None)),
                     "product", i.product_id) for i in order.items]
    if not lines:
        raise HTTPException(status_code=409, detail="This order has no items")
    if abs(sum((l.unit_amount * l.quantity for l in lines), Decimal(0)) - to_decimal(order.total)) > Decimal("0.01"):
        raise HTTPException(status_code=409, detail="The order total does not match its items. Ask support to check it")
    return Payable(
        purchase_type="cart_order", purchase_id=str(order.id), tenant_id=order.tenant_id, payer_user_id=order.user_id, payer_email=actor.email,
        payer_name=order.shipping_full_name,
        currency=_currency(order.currency), lines=lines, description=f"Order {str(order.id)[:8]}",
        country=iso_country(order.shipping_country), state=order.shipping_state,
    )


def _event_order(db: Session, actor, body) -> Payable:
    from app.models.event_aux_models import EventOrder
    from app.services import event_holds

    order_id = _uuid(body.purchase_id, "purchase_id")
    event_holds.expire_stale(db)                               # a hold that ran out is released first (it commits)
    order = db.get(EventOrder, order_id)
    if order is None:
        raise _not_found("Order")
    if not actor.is_super_admin and (actor.email or "").strip().lower() != (order.participant_email or "").strip().lower():
        raise _forbidden()
    if order.status == "expired":
        raise HTTPException(status_code=409, detail="The seat hold ran out before the payment. Check out again")
    if order.status in ("cancelled", "refunded") or order.payment_status not in ("pending", "failed"):
        raise HTTPException(status_code=409, detail="This order is not waiting for payment")
    event = order.event
    parts = [("Event registration", order.ticket_subtotal), ("Meals", order.meal_subtotal), ("Accommodation", order.accommodation_subtotal)]
    klass = clean_tax_class(getattr(event, "tax_class", None))
    lines = [PayLine(f"{label}: {event.title}" if event else label, to_decimal(value, Decimal(0)), 1, "event", klass) for label, value in parts
             if value is not None and to_decimal(value, Decimal(0)) > 0]
    if not lines:
        lines = [PayLine(f"Registration: {event.title}" if event else "Event registration", to_decimal(order.amount, Decimal(0)), 1, "event", klass)]
    country, state = business_place(db, getattr(event, "location_id", None), getattr(event, "enterprise_id", None)) if event else (None, None)
    return Payable(
        country=country, state=state,
        purchase_type="event_order", purchase_id=str(order.id), tenant_id=event.tenant_id if event else None, payer_user_id=None,
        payer_email=(order.participant_email or "").strip().lower() or actor.email, currency=_currency(order.currency, getattr(event, "currency", None)), lines=lines,
        payer_name=order.participant_name,
        description=f"Registration: {event.title}" if event else "Event registration",
    )


def _service_order(db: Session, actor, body) -> Payable:
    """A service booking waiting for payment (status pending, payment_status unpaid, its slot held). purchase_id = the booking id."""
    from app.models.service_booking_model import ServiceBooking
    from app.services import service_booking_service

    service_booking_service.expire_stale_holds(db)             # a hold that ran out is released first (it commits: before any lock)
    booking = db.query(ServiceBooking).filter(ServiceBooking.id == _uuid(body.purchase_id, "purchase_id")).with_for_update().first()
    if booking is None:
        raise _not_found("Booking")
    if not actor.is_super_admin and (booking.customer_user_id is None or str(booking.customer_user_id) != actor.id):
        raise _forbidden()
    if booking.status == "expired":
        raise HTTPException(status_code=409, detail="The hold on this slot ran out before the payment. Book again")
    if booking.status != "pending" or booking.payment_status != "unpaid":
        raise HTTPException(status_code=409, detail="This booking is not waiting for payment")
    service = booking.service
    participants = max(int(booking.participants or 1), 1)
    amount = to_decimal(booking.amount, Decimal(0))
    if amount <= 0:
        raise HTTPException(status_code=409, detail="This booking is free")
    location = getattr(service, "location", None)
    name = getattr(service, "service_name", None) or "Service"
    country, state = iso_country(getattr(location, "country", None)), getattr(location, "state", None)
    if not country:
        country, state = business_place(db, None, getattr(service, "enterprise_id", None))
    return Payable(
        purchase_type="service_order", purchase_id=str(booking.id), tenant_id=booking.tenant_id, payer_user_id=booking.customer_user_id,
        payer_email=booking.customer_email or actor.email, payer_name=booking.customer_name, currency=_currency(booking.currency, getattr(service, "currency", None)),
        lines=[PayLine(f"{name} ({booking.reference or str(booking.id)[:8]})", (amount / participants).quantize(Decimal("0.0001")), participants, "service",
                      clean_tax_class(getattr(service, "tax_class", None)), "service", booking.service_id)],
        description=f"Booking {booking.reference or str(booking.id)[:8]}: {name}", country=country, state=state,
    )


def _training_order(db: Session, actor, body) -> Payable:
    """A training order waiting for payment (payment_status pending or failed). purchase_id = the training order id."""
    from app.models.training_model import Training, TrainingOrder
    from app.services import training_holds

    order_id = _uuid(body.purchase_id, "purchase_id")
    training_holds.expire_stale(db, None)                      # a hold that ran out is released first (it commits: before any lock)
    order = db.query(TrainingOrder).filter(TrainingOrder.id == order_id).with_for_update().first()
    if order is None:
        raise _not_found("Order")
    if not actor.is_super_admin and (actor.email or "").strip().lower() != (order.participant_email or "").strip().lower():
        raise _forbidden()
    if order.status == "expired":
        raise HTTPException(status_code=409, detail="The seat hold ran out before the payment. Check out again")
    if order.status in ("cancelled", "refunded") or order.payment_status not in ("pending", "failed"):
        raise HTTPException(status_code=409, detail="This order is not waiting for payment")
    training = db.get(Training, order.training_id)
    quantity = max(int(str(order.quantity or "1") or 1), 1)
    amount = to_decimal(order.amount, Decimal(0))
    if amount <= 0:
        raise HTTPException(status_code=409, detail="This order is free")
    tenant = getattr(training, "tenant_id", None) or getattr(getattr(training, "enterprise", None), "tenant_id", None)
    title = getattr(training, "title", None) or "Training"
    country, state = business_place(db, getattr(training, "location_id", None), getattr(training, "enterprise_id", None))
    return Payable(
        purchase_type="training_order", purchase_id=str(order.id), tenant_id=tenant, payer_user_id=actor.user_uuid if actor.role == "customer" else None,
        payer_email=(order.participant_email or "").strip().lower() or actor.email, payer_name=order.participant_name,
        currency=_currency(order.currency, getattr(training, "currency", None)),
        lines=[PayLine(f"Training: {title}", (amount / quantity).quantize(Decimal("0.0001")), quantity, "training", clean_tax_class(getattr(training, "tax_class", None)))], description=f"Training: {title}",
        country=country, state=state,
    )


def _custom(db: Session, actor, body) -> Payable:
    if actor.role not in ("merchant", "super_admin"):
        raise HTTPException(status_code=403, detail="Only a business or the platform can ask a customer to pay")
    if not body.items:
        raise HTTPException(status_code=422, detail="Send the items to be paid for")
    if body.customer_user_id is None:
        raise HTTPException(status_code=422, detail="customer_user_id is required: who is being asked to pay")
    tenant = actor.tenant_id if actor.role == "merchant" else body.tenant_id
    if tenant is None:
        raise HTTPException(status_code=422, detail="tenant_id is required: which business is paid")
    if not body.item_currency:
        raise HTTPException(status_code=422, detail="item_currency is required: the currency the prices are in")
    lines = [PayLine(i.description or "Item", to_decimal(i.amount), i.quantity, i.category, clean_tax_class(i.tax_class)) for i in body.items]
    return Payable(
        purchase_type="custom", purchase_id=body.purchase_id or str(uuid4()), tenant_id=tenant, payer_user_id=body.customer_user_id,
        payer_email=(body.customer_email or "").strip().lower() or None, currency=(body.item_currency or body.currency).upper(), lines=lines,
        description=body.description or "Payment", prices_include_tax=bool(body.prices_include_tax), extra={"created_by": actor.id},
    )


def from_stored(payment) -> Payable:
    """The same payable again for a retry, from what the payment kept (custom payments have no order to read it from)."""
    stored = (payment.extra or {}).get("payable") or {}
    return Payable(
        purchase_type=payment.purchase_type, purchase_id=payment.purchase_id, tenant_id=payment.tenant_id, payer_user_id=payment.customer_user_id,
        payer_email=payment.customer_email, currency=payment.item_currency,
        lines=[PayLine(l["description"], to_decimal(l["unit_amount"]), int(l["quantity"]), l["category"], l.get("tax_class")) for l in stored.get("lines", [])],
        description=stored.get("description", ""), prices_include_tax=bool(stored.get("prices_include_tax")), extra=stored.get("extra") or {},
    )


def to_stored(payable: Payable) -> dict:
    return {"lines": [{"description": l.description, "unit_amount": format(l.unit_amount, "f"), "quantity": l.quantity, "category": l.category, "tax_class": l.tax_class} for l in payable.lines],
            "description": payable.description, "prices_include_tax": payable.prices_include_tax, "extra": payable.extra}


# ---------------------------------------------------------------- what paying / refunding does to the order

def on_paid(db: Session, payment) -> None:
    if payment.purchase_type == "subscription_cycle":
        from app.services.billing_subscriptions import on_paid as subscription_paid
        subscription_paid(db, payment)
        return
    if payment.purchase_type == "provider_verification":
        from app.services.provider_verification_fee import on_paid as verification_fee_paid
        verification_fee_paid(db, payment)
        return
    try:
        if payment.purchase_type == "cart_order":
            from app.models.cart_model import Order

            order = db.get(Order, UUID(payment.purchase_id))
            if order is not None and order.status == "pending":
                order.status = "confirmed"
                from app.services import cart_service

                cart_service.clear_paid_from_cart(db, order)     # the cart is kept until the order is paid: what it bought leaves the cart now
            elif order is not None and order.status in ("cancelled", "refunded"):
                _paid_without_fulfilment(payment, f"the order is {order.status}")
        elif payment.purchase_type == "service_order":
            from app.services import service_booking_service

            problem = service_booking_service.confirm_online_payment(db, UUID(payment.purchase_id), payment)
            if problem:
                _paid_without_fulfilment(payment, problem)
        elif payment.purchase_type == "training_order":
            problem = _confirm_training_order(db, UUID(payment.purchase_id))
            if problem:
                _paid_without_fulfilment(payment, problem)
        elif payment.purchase_type == "event_order":
            from app.models.event_aux_models import EventOrder
            from app.services import event_holds

            order = db.get(EventOrder, UUID(payment.purchase_id))
            if order is not None:
                problem, registered = event_holds.confirm_paid(db, order)       # confirms the order and the held registration
                if problem:
                    _paid_without_fulfilment(payment, problem)                  # cancelled / full meanwhile: flagged for refund
                elif registered:
                    payment.extra = {**(payment.extra or {}), "event_registration_confirmed": True}
    except Exception:
        logger.exception("could not update the order after payment %s", payment.id)


def _paid_without_fulfilment(payment, why: str) -> None:
    """Captured but nothing could be fulfilled (the slot / seat / order was released or cancelled meanwhile): flag the payment for recovery or refund."""
    payment.needs_reconciliation = True
    extra = dict(payment.extra or {})
    extra["fulfilment_problem"] = why
    payment.extra = extra
    logger.warning("payment %s captured without fulfilment: %s", payment.id, why)


def _confirm_training_order(db: Session, order_id: UUID) -> str | None:
    from app.models.training_model import TrainingEnrolment, TrainingOrder

    from app.models.training_model import Training
    from app.services import training_holds

    order = db.get(TrainingOrder, order_id)
    if order is None:
        return "the training order no longer exists"
    if order.status in ("cancelled", "refunded"):
        return f"the training order is {order.status}"
    enrolment = training_holds.enrolment_of(db, order)
    if order.status == "expired":
        # the hold ran out while the customer was paying: the seat is given back if the training still has room, else the payment is refunded
        if enrolment is None or enrolment.status != "expired" or not training_holds.seat_free(db, db.get(Training, order.training_id)):
            return "the seat hold ran out and the training has no free seat"
        enrolment.status = "pending_payment"
    order.payment_status, order.status, order.hold_expires_at = "paid", "confirmed", None
    if enrolment is not None and enrolment.status == "pending_payment":
        enrolment.status = "enrolled"                      # an approval-required enrolment stays pending_approval: paying does not approve it
    return None


def after_paid(payment) -> None:
    """After the payment is committed: tell the business about the booking / enrolment (the customer already gets payment_succeeded)."""
    if payment.purchase_type not in ("service_order", "training_order", "event_order") or payment.status not in ("succeeded",):
        return
    if payment.purchase_type == "event_order" and not (payment.extra or {}).get("event_registration_confirmed"):
        return

    def runner(payment_id: str, purchase_type: str, purchase_id: str):
        from app.db.database import SessionLocal

        try:
            with SessionLocal() as db:
                if purchase_type == "service_order":
                    from app.models.service_booking_model import ServiceBooking
                    from app.services import service_booking_notifications as notify

                    booking = db.get(ServiceBooking, UUID(purchase_id))
                    if booking is not None and booking.status == "confirmed":
                        notify.to_staff(db, booking, booking.service, "service_booking_new", "New appointment",
                                        f"A new appointment has been booked and paid for {booking.service.service_name} on {notify._when(booking, booking.service)}.")
                        from app.services import service_meetings

                        service_meetings.on_confirmed(db, booking)     # paid online appointment: its meeting, once the payment is verified
                        from app.services import scheduling_sync

                        scheduling_sync.booking_changed(booking.id)
                elif purchase_type == "event_order":
                    from app.models.event_aux_models import EventOrder, EventRegistration
                    from app.services import scheduling_sync
                    from app.services.notification_triggers import notify_registration_confirmation

                    order = db.get(EventOrder, UUID(purchase_id))
                    registration = (db.query(EventRegistration).filter(EventRegistration.event_id == order.event_id, EventRegistration.status == "confirmed",
                                                                       func.lower(EventRegistration.participant_email) == (order.participant_email or "").lower())
                                    .first()) if order is not None else None
                    if registration is not None:
                        notify_registration_confirmation(db, order.event, registration)
                        scheduling_sync.event_changed(order.event_id)       # the attendee's calendar invitation
                else:
                    from app.models.training_model import Training, TrainingEnrolment, TrainingOrder
                    from app.services import training_workflow_notifications

                    order = db.get(TrainingOrder, UUID(purchase_id))
                    training = db.get(Training, order.training_id) if order is not None else None
                    enrolment = (db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == order.training_id,
                                                                    func.lower(TrainingEnrolment.participant_email) == (order.participant_email or "").lower())
                                 .order_by(TrainingEnrolment.created_at.desc()).first()) if order is not None else None
                    if training is not None and enrolment is not None and enrolment.status == "enrolled":
                        training_workflow_notifications.notify_enrollment_confirmed_to_admins(training, enrolment)
                    if training is not None:
                        from app.services import scheduling_sync

                        scheduling_sync.training_changed(training.id)      # the paid learner's live-session invitations
        except Exception:
            logger.exception("notification after payment %s failed", payment_id)

    from app.services import payment_notifications

    payment_notifications._dispatch(runner, str(payment.id), payment.purchase_type, payment.purchase_id)     # a background thread, like every payment notification


def on_refunded(db: Session, payment, fully: bool) -> None:
    if payment.purchase_type == "provider_verification":
        from app.services.provider_verification_fee import on_refunded as verification_fee_refunded
        verification_fee_refunded(db, payment, fully)
        return
    if payment.purchase_type == "subscription_cycle" and fully:
        from app.models.payment_model import SubscriptionCycle
        from app.models.cart_model import Order
        cycle = db.get(SubscriptionCycle, UUID(payment.purchase_id))
        if cycle:
            cycle.status = "refunded"
            if cycle.fulfillment_order_id:
                order = db.get(Order, cycle.fulfillment_order_id)
                if order:
                    if order.status in ("pending", "confirmed", "processing"):
                        from app.services.order_service import restock
                        restock(db, order)
                    order.status = "refunded"
    if payment.purchase_type == "service_order":
        try:
            from app.models.service_booking_model import ServiceBooking

            booking = db.get(ServiceBooking, UUID(payment.purchase_id))
            if booking is not None:
                owed = to_decimal(booking.refund_amount, Decimal(0))
                refunded = to_decimal(payment.refunded_amount, Decimal(0))
                if fully or (owed > 0 and refunded >= owed):
                    booking.refund_status = "completed"            # confirmed by the gateway, not just recorded
                if fully:
                    booking.payment_status = "refunded"
        except Exception:
            logger.exception("could not update the booking after the refund of payment %s", payment.id)
    if fully and payment.purchase_type in ("event_order", "training_order"):
        try:
            if payment.purchase_type == "event_order":
                from app.models.event_aux_models import EventOrder as _Order
            else:
                from app.models.training_model import TrainingOrder as _Order
            booked = db.get(_Order, UUID(payment.purchase_id))
            if booked is not None and booked.status != "refunded":
                booked.status, booked.payment_status = "refunded", "refunded"     # a refund that finished later (retry, webhook) closes the order too
        except Exception:
            logger.exception("could not update the order after the refund of payment %s", payment.id)
    if not fully:
        return
    if (payment.extra or {}).get("coupon"):
        from app.services import coupon_service

        coupon_service.release(db, payment)            # a fully refunded order gives its coupon use back
    try:
        if payment.purchase_type == "cart_order":
            from app.models.cart_model import Order

            order = db.get(Order, UUID(payment.purchase_id))
            if order is not None:
                order.status = "refunded"
        elif payment.purchase_type == "event_order":
            from app.models.event_aux_models import EventOrder

            order = db.get(EventOrder, UUID(payment.purchase_id))
            if order is not None:
                order.payment_status = "refunded"
                order.status = "refunded"
        elif payment.purchase_type == "training_order":
            from app.models.training_model import TrainingOrder

            order = db.get(TrainingOrder, UUID(payment.purchase_id))
            if order is not None:
                order.payment_status, order.status = "refunded", "refunded"
    except Exception:
        logger.exception("could not update the order after the refund of payment %s", payment.id)
