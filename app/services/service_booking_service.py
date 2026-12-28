"""Service bookings: create, cancel, decide, change status, payment status, history and the answers (docs/service-bookings.md).

Payment is a status only (`payment_status` on the booking): nothing here talks to the payments module. A refund is the same: the booking records
the refund percent and amount and sets `refund_status: pending` (owed). `payment_status` stays `paid`: only a gateway refund may change it.

Who may do what:
  customer      books for themselves, sees their own bookings, cancels (instantly inside the free window, otherwise a request an admin decides)
  admin         (Enterprise Admin of the owning tenant) sees and manages every booking of the enterprise, books for a customer, decides cancellation requests
  provider      sees and updates (start, complete, no-show) the bookings assigned to them
  super_admin   everything
Everyone else gets 404 for a booking that is not theirs.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.enterprise_model import Enterprise
from app.models.service_booking_model import ServiceBooking, ServiceBookingEvent
from app.models.service_model import Service
from app.services import service_booking_notifications as notify
from app.services import service_booking_slots as slots

logger = logging.getLogger(__name__)

TERMINAL = ("completed", "cancelled", "no_show", "expired")
ADMIN_TRANSITIONS = {
    "pending": ("confirmed", "cancelled"),
    "confirmed": ("in_progress", "completed", "no_show", "cancelled"),
    "in_progress": ("completed",),
}
PROVIDER_TARGETS = ("in_progress", "completed", "no_show")


def check_in_lead() -> timedelta:
    """Start Session opens this long before the start (SERVICE_BOOKING_CHECK_IN_MINUTES_BEFORE)."""
    return timedelta(minutes=max(int(settings.SERVICE_BOOKING_CHECK_IN_MINUTES_BEFORE), 0))


def _read_only(actor) -> None:
    """Super Admin Service Booking Management is read-only for booking status changes."""
    if actor.role == "super_admin":
        raise _err(403, "SUPER_ADMIN_READ_ONLY", "Super Admin can view bookings but not change them: the business's Enterprise Admin manages them")


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"message": message, "code": code, **extra})


# ---------------------------------------------------------------- who is calling

@dataclass
class Actor:
    id: UUID
    role: str                      # customer | admin | provider | super_admin
    tenant_id: UUID | None = None
    name: str | None = None
    email: str | None = None
    token: str | None = None            # the caller's bearer token (the identity lookup of the enterprise's admins needs one)

    @property
    def is_staff(self) -> bool:
        return self.role in ("admin", "provider", "super_admin")


def actor_from(db: Session, user: dict, access_token: str | None = None) -> Actor:
    from app.core.auth_context import resolve_auth_tenant_id_with_db
    from app.core.catalog_access import resolve_catalog_role

    try:
        uid = UUID(str(user.get("id")))
    except (ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Invalid user identity")
    role = resolve_catalog_role(user) or "customer"
    tenant = None
    if role in ("admin", "provider"):
        try:
            tenant = UUID(str(resolve_auth_tenant_id_with_db(db, user, access_token=access_token)))
        except (ValueError, TypeError):
            raise _err(403, "TENANT_REQUIRED", "Authenticated tenant identity required")
    name = " ".join(str(user.get("name") or "").split())
    return Actor(id=uid, role=role, tenant_id=tenant, name=None if (not name or "@" in name) else name, email=(user.get("email") or None), token=access_token)


def _service_tenant(db: Session, service: Service) -> UUID | None:
    if service.tenant_id:
        return service.tenant_id
    enterprise = service.enterprise or db.get(Enterprise, service.enterprise_id)
    return getattr(enterprise, "tenant_id", None)


def _may_manage(db: Session, actor: Actor, service: Service) -> bool:
    if actor.role == "super_admin":
        return True
    if actor.role in ("admin", "provider") and _service_tenant(db, service) == actor.tenant_id:
        return actor.role == "admin" or service.provider_user_id == actor.id
    return False


def _load(db: Session, booking_id: UUID) -> ServiceBooking:
    booking = db.get(ServiceBooking, booking_id)
    if booking is None:
        raise _err(404, "BOOKING_NOT_FOUND", "Booking not found")
    return booking


def can_view(actor: Actor, booking: ServiceBooking) -> bool:
    if actor.role == "super_admin":
        return True
    if actor.role == "admin":
        return booking.tenant_id == actor.tenant_id
    if actor.role == "provider":
        return booking.tenant_id == actor.tenant_id and booking.provider_user_id == actor.id
    return booking.customer_user_id == actor.id


def get_for(db: Session, actor: Actor, booking_id: UUID) -> ServiceBooking:
    booking = _load(db, booking_id)
    if not can_view(actor, booking):
        raise _err(404, "BOOKING_NOT_FOUND", "Booking not found")
    return booking


# ---------------------------------------------------------------- history and status

def _log(db: Session, booking: ServiceBooking, action: str, actor: Actor | None, *, from_status=None, to_status=None, reason=None, detail=None) -> None:
    db.add(ServiceBookingEvent(
        booking_id=booking.id, action=action, from_status=from_status, to_status=to_status, actor_id=actor.id if actor else None,
        actor_role=actor.role if actor else "system", actor_name=actor.name if actor else None, reason=reason, detail=detail,
    ))


def _move(db: Session, booking: ServiceBooking, new_status: str, actor: Actor | None, action: str, reason: str | None = None, detail: dict | None = None) -> None:
    previous = booking.status
    booking.status = new_status
    booking.updated_at = slots.now_utc()
    _log(db, booking, action, actor, from_status=previous, to_status=new_status, reason=reason, detail=detail)
    if new_status != "confirmed":            # a cancellation request, a cancellation or attendance closes an open reschedule and frees its held slot
        from app.services import service_booking_reschedule as reschedules

        reschedules.close_open(db, booking, f"The booking became {new_status.replace('_', ' ')}")


def expire_stale_holds(db: Session, now: datetime | None = None) -> int:
    """Unpaid bookings whose hold ran out give their place back (status `expired`)."""
    now = now or slots.now_utc()
    rows = db.query(ServiceBooking).filter(ServiceBooking.status == "pending", ServiceBooking.payment_status == "unpaid",
                                           ServiceBooking.hold_expires_at.isnot(None), ServiceBooking.hold_expires_at <= now).all()
    for booking in rows:
        _move(db, booking, "expired", None, "expired", "The payment was not made in time")
        booking.hold_expires_at = None
    if rows:
        db.commit()
        for booking in rows:
            notify.payment_expired(db, booking, booking.service)
    from app.services import service_booking_reschedule as reschedules

    reschedules.expire_stale(db, now)
    return len(rows)


def make_reference(booking_id: UUID) -> str:
    """The booking reference people see and search: "SB-" + the first 10 hex digits of the id (the migration fills old rows the same way)."""
    return "SB-" + booking_id.hex[:10].upper()


def source_of(booking: ServiceBooking) -> str:
    return "manual" if booking.created_by_role in ("admin", "provider", "super_admin") else "customer"


def stage_of(booking: ServiceBooking) -> str:
    """One word for what the booking is waiting for. `pending` alone used to mean two things:
    pending_payment   a paid booking holding its slot until it is paid
    legacy_pending_approval   a booking made before approval was retired that still waits for an admin (never created any more)"""
    if booking.status == "pending":
        return "pending_payment" if booking.payment_status == "unpaid" else "legacy_pending_approval"
    return booking.status


def cancelled_by_of(booking: ServiceBooking) -> str | None:
    if booking.status != "cancelled" and booking.cancelled_at is None:
        return None
    role = booking.cancelled_by_role
    return "customer" if role == "customer" else "system" if role in (None, "system") else "merchant"


def _apply_refund(booking: ServiceBooking, percent: int) -> None:
    """Record a refund on the booking (status only: no money moves here)."""
    percent = max(0, min(100, int(percent)))
    booking.refund_percent = percent
    if booking.payment_status == "paid":
        booking.refund_amount = round((booking.amount or 0) * percent / 100, 2)
        booking.refund_status = "pending" if booking.refund_amount > 0 else None      # owed; the booking stays cancelled whatever happens to the refund
    else:
        booking.refund_amount = 0.0
        booking.refund_status = None


# ---------------------------------------------------------------- create

def create_booking(db: Session, actor: Actor, body, idempotency_key: str | None = None) -> tuple[ServiceBooking, bool]:
    """Returns (booking, created). A repeated request with the same Idempotency-Key returns the first booking (created=False)."""
    key = (idempotency_key or "").strip()[:100] or None
    if key:
        existing = db.query(ServiceBooking).filter(ServiceBooking.created_by == actor.id, ServiceBooking.idempotency_key == key).first()
        if existing is not None:
            return existing, False
    expire_stale_holds(db)            # before the lock: it commits, and a commit would release the lock taken next
    service = db.query(Service).filter(Service.id == body.service_id, Service.is_deleted.is_(False)).with_for_update().first()   # one booking at a time per service
    if service is None:
        raise _err(404, "SERVICE_NOT_FOUND", "Service not found")
    manual = actor.is_staff
    if manual and not _may_manage(db, actor, service):
        raise _err(403, "NOT_YOUR_SERVICE", "This service belongs to another enterprise or provider")
    if not manual and (body.customer_user_id not in (None, actor.id)):
        raise _err(403, "BOOK_FOR_SELF_ONLY", "You can only book for yourself")
    reason = slots.bookable_reason(service)
    if reason:
        raise _err(409, "SERVICE_NOT_BOOKABLE", reason)

    try:
        starts = slots.parse_aware(body.starts_at)
    except ValueError as exc:
        raise _err(422, "INVALID_STARTS_AT", str(exc))
    modes = slots.delivery_modes_of(service)
    mode = body.delivery_mode or (modes[0] if len(modes) == 1 else None)
    if mode is None:
        raise _err(422, "DELIVERY_MODE_REQUIRED", "Choose how you will attend", delivery_modes=modes)
    if mode not in modes:
        raise _err(422, "DELIVERY_MODE_NOT_OFFERED", "This service is not offered that way", delivery_modes=modes)
    if body.provider_id is not None and body.provider_id != service.provider_user_id:
        raise _err(422, "PROVIDER_NOT_FOR_SERVICE", "That provider does not offer this service")
    participants = body.participants or 1
    if manual and not (body.customer_name or body.customer_user_id):
        raise _err(422, "CUSTOMER_REQUIRED", "customer_name (or customer_user_id) is required when booking for a customer")

    now = slots.now_utc()
    slot = slots.find_slot(db, service, starts, now)
    if slot is None:
        raise _err(422, "SLOT_NOT_OFFERED", "That time is not one of the service's bookable slots")
    if starts <= now:
        raise _err(409, "SLOT_IN_THE_PAST", "That time has passed")
    if slot.reason == "blocked":
        raise _err(409, "SLOT_BLOCKED", "The clinic is not available at that time")
    if slot.reason in ("too_soon", "too_far") and not manual:
        raise _err(409, "SLOT_NOT_BOOKABLE", "That time is too soon or too far ahead to book", slot_reason=slot.reason)
    if slot.reason == "provider_busy":
        raise _err(409, "PROVIDER_UNAVAILABLE", "The provider is booked at that time")
    if slot.reason == "full" or participants > slot.available_seats:
        raise _err(409, "SLOT_FULL", "That slot is full", available_seats=slot.available_seats)

    customer_id = body.customer_user_id if manual else actor.id
    email = (body.customer_email if manual else actor.email) or None
    name = (body.customer_name if manual else actor.name) or None
    dup = db.query(ServiceBooking.id).filter(
        ServiceBooking.service_id == service.id, ServiceBooking.starts_at == starts, slots.holding_clause(now),
        or_(*([ServiceBooking.customer_user_id == customer_id] if customer_id else []), *([func.lower(ServiceBooking.customer_email) == email.lower()] if email else []),
            *([] if (customer_id or email) else [ServiceBooking.id.is_(None)])),
    ).first()
    if dup is not None:
        raise _err(409, "DUPLICATE_BOOKING", "There is already a booking for this person at that time", booking_id=str(dup[0]))

    amount = round(float(service.service_price or 0) * participants, 2)
    enterprise = service.enterprise or db.get(Enterprise, service.enterprise_id)
    from app.services import physician_consultations

    physician_consultations.ensure_accepting(enterprise)
    free_number = physician_consultations.claim_free(db, service, enterprise, customer_id, email) if amount > 0 else None      # a patient's first consultations with a physician cost nothing
    if free_number:
        amount = 0.0
    if body.paid and actor.role == "provider":      # a Provider cannot modify payments (docs: Provider permissions), so they cannot mark a booking paid either
        raise _err(403, "PROVIDER_CANNOT_RECORD_PAYMENT", "Only the Enterprise Admin can record a payment")
    paid_up = bool(manual and body.paid and amount > 0)
    if amount > 0 and not paid_up:
        status, payment, hold = "pending", "unpaid", now + timedelta(minutes=settings.SERVICE_BOOKING_HOLD_MINUTES)
    elif amount > 0:
        status, payment, hold = "confirmed", "paid", None
    else:
        status, payment, hold = "confirmed", "not_required", None          # no approval step: `requires_approval` is retired for new bookings
    booking_id = uuid4()
    booking = ServiceBooking(
        id=booking_id, reference=make_reference(booking_id), tenant_id=_service_tenant(db, service), enterprise_id=service.enterprise_id, service_id=service.id, customer_user_id=customer_id,
        customer_name=name, customer_email=email, customer_phone=body.customer_phone if manual else None, created_by=actor.id, created_by_role=actor.role,
        provider_user_id=service.provider_user_id, provider_name=service.provider_name or service.instructor_name, delivery_mode=mode, starts_at=starts,
        ends_at=starts + timedelta(minutes=slots.duration_of(service)), time_zone=service.time_zone or slots.DEFAULT_TIME_ZONE, participants=participants,
        status=status, payment_status=payment, amount=amount, currency=service.currency, paid_at=now if paid_up else None, hold_expires_at=hold,
        notes=(body.notes or None), idempotency_key=key, free_consultation=bool(free_number), free_consultation_number=free_number,
    )
    db.add(booking)
    db.flush()
    _log(db, booking, "created", actor, to_status=status, detail={"payment_status": payment, "participants": participants, "on_behalf": manual, **({"free_consultation": free_number} if free_number else {})})
    if paid_up:
        _log(db, booking, "paid", actor, detail={"amount": amount})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(ServiceBooking).filter(ServiceBooking.created_by == actor.id, ServiceBooking.idempotency_key == key).first() if key else None
        if existing is not None:
            return existing, False
        raise
    db.refresh(booking)
    booking.service = service
    notify.booking_created(db, booking, service, actor.token)
    if booking.status == "confirmed":
        from app.services import service_meetings

        service_meetings.on_confirmed(db, booking)          # online appointment: its meeting is created when automatic links are on
        from app.services import scheduling_sync

        scheduling_sync.booking_changed(booking.id)        # the business's calendar and the customer's invitation
    return booking, True


# ---------------------------------------------------------------- payment status (no gateway)

def mark_paid(db: Session, actor: Actor, booking_id: UUID, reference: str | None = None) -> ServiceBooking:
    booking = get_for(db, actor, booking_id)
    service = booking.service
    if actor.role == "customer":
        if not settings.service_booking_demo_payment:
            raise _err(403, "PAYMENT_NOT_AVAILABLE", "Payment is not available in the app yet: ask the clinic to record it")
    elif not _may_manage(db, actor, service) or actor.role == "provider":
        raise _err(403, "NOT_ALLOWED", "Only the Enterprise Admin can record a payment")
    else:
        _read_only(actor)
    expire_stale_holds(db)
    db.refresh(booking)
    if booking.status == "expired":
        raise _err(409, "HOLD_EXPIRED", "The hold on this slot ran out before the payment. Book again")
    if booking.payment_status != "unpaid":
        raise _err(409, "NOTHING_TO_PAY", "This booking does not need a payment" if booking.payment_status == "not_required" else "This booking is already paid")
    if booking.status in TERMINAL:
        raise _err(409, "BOOKING_CLOSED", f"This booking is {booking.status}")
    booking.payment_status, booking.paid_at, booking.hold_expires_at = "paid", slots.now_utc(), None
    _log(db, booking, "paid", actor, detail={"amount": booking.amount, "reference": reference})
    if booking.status == "pending":
        _move(db, booking, "confirmed", actor, "confirmed", "Paid")          # a verified payment confirms: there is no approval step any more
    db.commit()
    db.refresh(booking)
    notify.booking_paid(db, booking, service, actor.token)
    return booking


# ---------------------------------------------------------------- cancellation

def cancel_decision(booking: ServiceBooking, service: Service, now: datetime | None = None) -> dict:
    """What happens if the customer cancels now: {"mode": instant | request | blocked, "reason", "refund_percent"}."""
    now = now or slots.now_utc()
    rules = slots.rules_of(service)
    if booking.status in TERMINAL:
        return {"mode": "blocked", "reason": f"This booking is {booking.status.replace('_', ' ')}", "refund_percent": 0}
    if booking.status == "cancellation_requested":
        return {"mode": "blocked", "reason": "A cancellation request is already waiting for the clinic", "refund_percent": 0}
    if booking.status == "in_progress" or now >= booking.starts_at:
        return {"mode": "blocked", "reason": "This booking has already started", "refund_percent": 0}
    if booking.status == "pending":
        return {"mode": "instant", "reason": None, "refund_percent": rules["refund_percent_before"] if booking.payment_status == "paid" else 0}
    hours_left = (booking.starts_at - now).total_seconds() / 3600
    if hours_left >= rules["free_cancellation_hours"]:
        return {"mode": "instant", "reason": None, "refund_percent": rules["refund_percent_before"]}
    if rules["allow_request_after_window"]:
        return {"mode": "request", "reason": None, "refund_percent": rules["refund_percent_after"]}
    return {"mode": "blocked", "reason": f"Free cancellation ended {rules['free_cancellation_hours']} hours before the start", "refund_percent": 0}


def policy_summary(service: Service) -> str:
    rules = slots.rules_of(service)
    hours = rules["free_cancellation_hours"]
    text = f"Free cancellation until {hours} hours before the start" if hours else "Cancel any time before the start"
    if rules["allow_request_after_window"] and hours:
        text += "; after that you can ask and the clinic decides"
    return text


def cancel_booking(db: Session, actor: Actor, booking_id: UUID, reason: str | None, refund_percent: int | None = None) -> ServiceBooking:
    booking = get_for(db, actor, booking_id)
    service = booking.service
    reason = " ".join((reason or "").split()) or None
    if actor.is_staff:
        if actor.role == "provider" or not _may_manage(db, actor, service):
            raise _err(403, "NOT_ALLOWED", "Only the Enterprise Admin can cancel a customer's booking")
        return change_status(db, actor, booking_id, "cancelled", reason, refund_percent)
    decision = cancel_decision(booking, service)
    if decision["mode"] == "blocked":
        raise _err(409, "CANCEL_NOT_ALLOWED", decision["reason"], policy=policy_summary(service))
    if decision["mode"] == "request":
        if not reason or len(reason) < 3:
            raise _err(422, "REASON_REQUIRED", "Tell the clinic why you want to cancel (at least 3 characters)")
        booking.status_before_request = booking.status
        booking.cancel_reason, booking.cancellation_requested_at = reason, slots.now_utc()
        _move(db, booking, "cancellation_requested", actor, "cancellation_requested", reason)
        db.commit()
        db.refresh(booking)
        notify.cancellation_requested(db, booking, service, actor.token)
        return booking
    booking.cancel_reason, booking.cancelled_at, booking.cancelled_by, booking.cancelled_by_role = reason, slots.now_utc(), actor.id, "customer"
    booking.hold_expires_at = None
    _apply_refund(booking, decision["refund_percent"])
    _move(db, booking, "cancelled", actor, "cancelled", reason, {"refund_percent": booking.refund_percent})
    db.commit()
    db.refresh(booking)
    notify.booking_cancelled(db, booking, service, by_customer=True, access_token=actor.token)
    start_online_refund(db, booking)
    _meeting_cancelled(db, booking)
    return booking


def decide_cancellation(db: Session, actor: Actor, booking_id: UUID, approve: bool, reason: str | None, refund_percent: int | None = None) -> ServiceBooking:
    booking = get_for(db, actor, booking_id)
    service = booking.service
    _read_only(actor)
    if actor.role != "admin" or not _may_manage(db, actor, service):
        raise _err(403, "NOT_ALLOWED", "Only the Enterprise Admin can decide a cancellation request")
    if booking.status != "cancellation_requested":
        raise _err(409, "NO_REQUEST", "There is no cancellation request waiting on this booking")
    reason = " ".join((reason or "").split()) or None
    now = slots.now_utc()
    if approve:
        booking.cancelled_at, booking.cancelled_by, booking.cancelled_by_role = now, actor.id, actor.role
        booking.decision_reason = reason
        booking.hold_expires_at = None
        _apply_refund(booking, refund_percent if refund_percent is not None else slots.rules_of(service)["refund_percent_after"])
        _move(db, booking, "cancelled", actor, "cancellation_approved", reason, {"refund_percent": booking.refund_percent})
        db.commit()
        db.refresh(booking)
        notify.booking_cancelled(db, booking, service, by_customer=False)
        start_online_refund(db, booking)
        _meeting_cancelled(db, booking)
        return booking
    if not reason or len(reason) < 3:
        raise _err(422, "REASON_REQUIRED", "A reason is required to reject a cancellation request (at least 3 characters)")
    booking.decision_reason = reason
    _move(db, booking, booking.status_before_request or "confirmed", actor, "cancellation_rejected", reason)
    booking.status_before_request = None
    db.commit()
    db.refresh(booking)
    notify.cancellation_rejected(db, booking, service)
    return booking


# ---------------------------------------------------------------- admin status changes

def _role_options(booking: ServiceBooking, actor: Actor) -> list[str]:
    """What the caller's role may move the booking to from its status (no clock)."""
    if actor.role == "super_admin" or booking.status == "cancellation_requested":
        return []
    options = list(ADMIN_TRANSITIONS.get(booking.status, ()))
    if actor.role == "provider":
        options = [o for o in options if o in PROVIDER_TARGETS]
    return options


def allowed_next(booking: ServiceBooking, actor: Actor, now: datetime | None = None) -> list[str]:
    """What the caller may do RIGHT NOW: by role and status, and by the clock (Start opens SERVICE_BOOKING_CHECK_IN_MINUTES_BEFORE before the start,
    Completed once it has started, No-show once it has ended) and payment (a paid booking is confirmed only once it is paid)."""
    now = now or slots.now_utc()
    out = []
    for option in _role_options(booking, actor):
        if option == "in_progress" and now < booking.starts_at - check_in_lead():
            continue
        if option == "completed" and now < booking.starts_at:
            continue
        if option == "no_show" and now < booking.ends_at:
            continue
        if option == "confirmed" and (booking.amount or 0) > 0 and booking.payment_status != "paid":
            continue
        out.append(option)
    return out


def change_status(db: Session, actor: Actor, booking_id: UUID, new_status: str, reason: str | None = None, refund_percent: int | None = None) -> ServiceBooking:
    booking = get_for(db, actor, booking_id)
    service = booking.service
    _read_only(actor)
    if not actor.is_staff or not _may_manage(db, actor, service):
        raise _err(403, "NOT_ALLOWED", "Only the clinic's staff can change a booking's status")
    if booking.status == "cancellation_requested":
        raise _err(409, "DECIDE_THE_REQUEST", "This booking has a cancellation request: approve or reject it")
    allowed = _role_options(booking, actor)
    if new_status not in allowed:
        raise _err(409, "INVALID_TRANSITION", f"A {booking.status.replace('_', ' ')} booking cannot become {new_status.replace('_', ' ')}", allowed=allowed)
    reason = " ".join((reason or "").split()) or None
    now = slots.now_utc()
    if new_status == "confirmed" and (booking.amount or 0) > 0 and booking.payment_status != "paid":
        raise _err(409, "PAYMENT_REQUIRED", "This booking is not paid yet: record the payment first")
    if new_status == "in_progress" and now < booking.starts_at - check_in_lead():
        raise _err(409, "NOT_STARTED", "It is too early to start this booking", opens_at=slots.to_local_iso(booking.starts_at - check_in_lead(), slots.tz_of(service)))
    if new_status == "completed" and now < booking.starts_at:
        raise _err(409, "NOT_STARTED", "This booking has not started yet")
    if new_status == "no_show" and now < booking.ends_at:
        raise _err(409, "NOT_ENDED", "A no-show can be marked only after the appointment has ended",
                   opens_at=slots.to_local_iso(booking.ends_at, slots.tz_of(service)))
    if new_status == "cancelled":
        if not reason or len(reason) < 3:
            raise _err(422, "REASON_REQUIRED", "A reason is required to cancel a booking (at least 3 characters)")
        booking.cancel_reason, booking.cancelled_at, booking.cancelled_by, booking.cancelled_by_role = reason, now, actor.id, actor.role
        booking.hold_expires_at = None
        _apply_refund(booking, refund_percent if refund_percent is not None else settings.SERVICE_BOOKING_MERCHANT_REFUND_PERCENT)     # the clinic cancelled
    if new_status == "in_progress":
        booking.checked_in_at = now
    if new_status == "completed":
        booking.completed_at = now
    _move(db, booking, new_status, actor, new_status, reason, {"refund_percent": booking.refund_percent} if new_status == "cancelled" else None)
    db.commit()
    db.refresh(booking)
    if new_status == "completed":
        _reward(db, booking)
    {"confirmed": lambda: notify.booking_confirmed(db, booking, service), "cancelled": lambda: notify.booking_cancelled(db, booking, service, by_customer=False),
     "completed": lambda: notify.completed(db, booking, service), "no_show": lambda: notify.no_show(db, booking, service)}.get(new_status, lambda: None)()
    if new_status == "cancelled":
        start_online_refund(db, booking)
        _meeting_cancelled(db, booking)
    if new_status == "confirmed":
        from app.services import service_meetings

        service_meetings.on_confirmed(db, booking)
    if new_status != "cancelled":                       # (a cancellation already did this in _meeting_cancelled)
        from app.services import scheduling_sync

        scheduling_sync.booking_changed(booking.id)
    return booking


def _meeting_cancelled(db: Session, booking: ServiceBooking) -> None:
    """The cancelled booking's own meeting is deleted at the provider (a shared slot meeting only once nobody is left in it); its calendar
    entry is removed and the customer gets a cancellation for their invitation."""
    from app.services import scheduling_sync, service_meetings

    service_meetings.on_cancelled(db, booking)
    scheduling_sync.booking_changed(booking.id)


# ---------------------------------------------------------------- the answers

def _venue(service: Service) -> dict | None:
    location = service.location
    if location is None:
        return {"name": None, "instructions": service.venue_instructions} if service.venue_instructions else None
    return {
        "name": location.location_name, "line1": location.address_line_1, "line2": location.address_line_2, "city": location.city, "state": location.state,
        "postal_code": location.postal_code, "country": location.country, "lat": location.latitude, "lng": location.longitude, "phone": location.phone,
        "instructions": service.venue_instructions,
    }


def _meeting(booking: ServiceBooking, service: Service, staff: bool, now: datetime, link: dict) -> dict | None:
    """The booking's meeting: the generated one (service_meetings), else the Service's pasted link. Customers see the link only in the
    joining window and only while confirmed; staff (Enterprise Admin, assigned Provider) always, with its status and any failure."""
    joins = booking.starts_at - timedelta(minutes=settings.SERVICE_BOOKING_JOIN_MINUTES_BEFORE)
    open_now = booking.status in ("confirmed", "in_progress") and joins <= now <= booking.ends_at + timedelta(minutes=30)
    show = bool(link["url"]) and (staff or open_now)
    out = {
        "provider": link["provider"], "joins_at": slots.to_local_iso(joins, slots.tz_of(service)), "available": bool(link["url"]) and open_now,
        "url": link["url"] if show else None, "passcode": link["passcode"] if show else None, "instructions": link["instructions"] if show else None,
        "link_source": link["source"],
    }
    if staff:
        out.update({"status": link["status"], "last_error": link["last_error"], "attempts": link["attempts"], "dial_in": link["dial_in"],
                    "needs_attention": link["status"] == "failed"})
    return out


def _join_state(booking: ServiceBooking, service: Service, now: datetime, link: dict | None = None) -> tuple[bool, str | None]:
    if booking.delivery_mode == "in_person":
        return False, None
    if booking.status not in ("confirmed", "in_progress"):
        return False, "This booking is not confirmed"
    if not (link["url"] if link is not None else service.meeting_url):
        return False, "The clinic has not added the meeting link yet"
    joins = booking.starts_at - timedelta(minutes=settings.SERVICE_BOOKING_JOIN_MINUTES_BEFORE)
    if now < joins:
        return False, f"The meeting link opens {settings.SERVICE_BOOKING_JOIN_MINUTES_BEFORE} minutes before the start"
    if now > booking.ends_at + timedelta(minutes=30):
        return False, "This session has ended"
    return True, None


def booking_view(db: Session, booking: ServiceBooking, actor: Actor, *, detail: bool = True) -> dict:
    service = booking.service
    tz = slots.tz_of(service)
    now = slots.now_utc()
    staff = actor.is_staff
    enterprise = service.enterprise
    decision = cancel_decision(booking, service, now)
    from app.services import service_meetings

    link = service_meetings.resolve(db, booking) if booking.delivery_mode in ("virtual", "hybrid") else None
    can_join, join_reason = _join_state(booking, service, now, link)
    from app.services import service_booking_reschedule as reschedules

    reschedule_ok, reschedule_why = reschedules.eligibility(db, booking, actor, now)
    active = reschedules.open_for(db, booking.id)
    if staff:                              # staff: what THEY may do (an Enterprise Admin cancels with a reason, whatever the customer's policy says)
        can_cancel = "cancelled" in allowed_next(booking, actor, now)
        cancel_mode = "instant" if can_cancel else None
        cancel_blocked = None if can_cancel else ("Providers cannot cancel bookings" if actor.role == "provider" else
                                                  "Super Admin is read only" if actor.role == "super_admin" else f"This booking is {booking.status.replace('_', ' ')}")
    else:                                  # the customer: their own cancellation policy
        can_cancel = decision["mode"] != "blocked"
        cancel_mode = decision["mode"] if can_cancel else None
        cancel_blocked = decision["reason"]
    row = {
        "id": booking.id, "reference": booking.reference or make_reference(booking.id), "status": booking.status, "stage": stage_of(booking), "source": source_of(booking),
        "payment_status": booking.payment_status, "free_consultation": bool(booking.free_consultation), "free_consultation_number": booking.free_consultation_number,
        "refund_status": live_refund_status(db, booking), "service_id": booking.service_id, "service_name": service.service_name,
        "provider_id": booking.provider_user_id, "provider_name": booking.provider_name, "enterprise_id": booking.enterprise_id,
        "enterprise_name": getattr(enterprise, "business_short_name", None), "delivery_mode": booking.delivery_mode,
        "starts_at": slots.to_local_iso(booking.starts_at, tz), "ends_at": slots.to_local_iso(booking.ends_at, tz), "timezone": booking.time_zone,
        "participants": booking.participants, "amount": booking.amount, "currency": booking.currency,
        "can_cancel": can_cancel, "cancel_mode": cancel_mode,
        "can_reschedule": reschedule_ok, "reschedule_blocked_reason": reschedule_why, "reschedule_count": reschedules.accepted_count(db, booking.id),
        "active_reschedule": reschedules.view(active, tz) if active is not None else None, "can_join": can_join, "can_check_in": False,
        "customer": {"user_id": booking.customer_user_id, "name": booking.customer_name, "email": booking.customer_email, "phone": booking.customer_phone},
        "created_at": slots.to_local_iso(booking.created_at, tz),
    }
    if not detail:
        return row
    row.update({
        "duration_minutes": slots.duration_of(service),
        "venue": _venue(service) if booking.delivery_mode in ("in_person", "hybrid") else None,
        "meeting": _meeting(booking, service, staff, now, link) if link is not None else None,
        "cancel_blocked_reason": cancel_blocked, "join_blocked_reason": join_reason, "calendar_ics_path": f"/api/v1/service-bookings/{booking.id}/calendar.ics", "cancellation_policy_summary": policy_summary(service),
        "cancellation_policy": service.cancellation_policy, "hold_expires_at": slots.to_local_iso(booking.hold_expires_at, tz),
        "cancellation": {
            "requested_at": slots.to_local_iso(booking.cancellation_requested_at, tz), "reason": booking.cancel_reason, "decision_reason": booking.decision_reason,
            "cancelled_at": slots.to_local_iso(booking.cancelled_at, tz), "cancelled_by_role": booking.cancelled_by_role, "cancelled_by": cancelled_by_of(booking),
            "refund_percent": booking.refund_percent, "refund_amount": booking.refund_amount,
            "refund_status": booking.refund_status,
        },
        "payment_id": None, "qr_payload": None, "notes": booking.notes if staff or booking.created_by == actor.id else None,
        "history": [
            {"action": e.action, "from_status": e.from_status, "to_status": e.to_status, "actor_role": e.actor_role, "actor_name": e.actor_name if staff else None,
             "reason": e.reason, "at": slots.to_local_iso(e.created_at, tz)} for e in booking.history
        ],
    })
    if staff:
        row["allowed_statuses"] = allowed_next(booking, actor)
        row["created_by_role"] = booking.created_by_role
    return row


# ---------------------------------------------------------------- lists

def _paged(query, page: int, page_size: int):
    total = query.count()
    return query.offset((page - 1) * page_size).limit(page_size).all(), total


def _apply_when(query, when: str | None, now: datetime):
    """The id breaks ties, so the order is the same on every page (bookings starting at the same time never move between pages)."""
    if when == "upcoming":
        return query.filter(ServiceBooking.starts_at >= now, ServiceBooking.status.in_(slots.ACTIVE_STATUSES)).order_by(ServiceBooking.starts_at.asc(), ServiceBooking.id.asc())
    if when == "past":
        return query.filter(or_(ServiceBooking.starts_at < now, ServiceBooking.status.in_(TERMINAL))).order_by(ServiceBooking.starts_at.desc(), ServiceBooking.id.desc())
    return query.order_by(ServiceBooking.starts_at.desc(), ServiceBooking.id.desc())


def list_mine(db: Session, actor: Actor, *, status: str | None, when: str | None, page: int, page_size: int) -> dict:
    expire_stale_holds(db)
    query = db.query(ServiceBooking).filter(ServiceBooking.customer_user_id == actor.id)
    if status:
        query = query.filter(ServiceBooking.status.in_([s.strip() for s in status.split(",") if s.strip()]))
    now = slots.now_utc()
    rows, total = _paged(_apply_when(query, when, now), page, page_size)
    return {"items": [booking_view(db, b, actor, detail=False) for b in rows], "total": total, "page": page, "page_size": page_size}


def list_for_enterprise(
    db: Session, actor: Actor, enterprise_id: UUID, *, status: str | None = None, service_id: UUID | None = None, provider_id: UUID | None = None,
    payment_status: str | None = None, q: str | None = None, date_from: date | None = None, date_to: date | None = None, when: str | None = None,
    only_requests: bool = False, page: int = 1, page_size: int = 20, source: str | None = None, delivery_mode: str | None = None, stage: str | None = None,
    refund_status: str | None = None,
) -> dict:
    enterprise = db.query(Enterprise).filter(Enterprise.id == enterprise_id, Enterprise.is_deleted.is_(False)).first() if hasattr(Enterprise, "is_deleted") else db.get(Enterprise, enterprise_id)
    if enterprise is None or not actor.is_staff or (actor.role != "super_admin" and enterprise.tenant_id != actor.tenant_id):
        raise _err(404, "ENTERPRISE_NOT_FOUND", "Enterprise not found")
    expire_stale_holds(db)
    query = db.query(ServiceBooking).join(Service, Service.id == ServiceBooking.service_id).filter(ServiceBooking.enterprise_id == enterprise_id)
    if actor.role == "provider":
        query = query.filter(ServiceBooking.provider_user_id == actor.id)
    if only_requests:
        query = query.filter(ServiceBooking.status == "cancellation_requested")
        status = None
    query = _apply_filters(query, status=status, service_id=service_id, provider_id=provider_id, payment_status=payment_status, refund_status=refund_status,
                           source=source, delivery_mode=delivery_mode, stage=stage, q=q, date_from=date_from, date_to=date_to)
    now = slots.now_utc()
    query = query.order_by(ServiceBooking.cancellation_requested_at.asc()) if only_requests else _apply_when(query, when, now)
    rows, total = _paged(query, page, page_size)
    return {"items": [booking_view(db, b, actor, detail=False) for b in rows], "total": total, "page": page, "page_size": page_size}


def _reward(db: Session, booking: ServiceBooking) -> None:
    """Points for the customer of a completed appointment (never fails the status change)."""
    from app.services import gamification_service

    gamification_service.record(db, user_id=booking.customer_user_id, event_key="appointment_completed", source_id=booking.id,
                                display_name=booking.customer_name, tenant_id=booking.tenant_id)
    if booking.customer_user_id:
        from app.services import feedback_prompts

        feedback_prompts.invite(db, user_id=booking.customer_user_id, trigger="after_appointment", related_type="service_booking", related_id=booking.id)


def _stage_clause(stage: str):
    if stage == "pending_payment":
        return (ServiceBooking.status == "pending") & (ServiceBooking.payment_status == "unpaid")
    if stage == "legacy_pending_approval":
        return (ServiceBooking.status == "pending") & (ServiceBooking.payment_status != "unpaid")
    return ServiceBooking.status == stage


def summary_for_enterprise(db: Session, actor: Actor, enterprise_id: UUID) -> dict:
    """The dashboard counts: upcoming, pending payment, change requests, the approval bookings left from before, and every status."""
    enterprise = db.get(Enterprise, enterprise_id)
    if enterprise is None or not actor.is_staff or (actor.role != "super_admin" and enterprise.tenant_id != actor.tenant_id):
        raise _err(404, "ENTERPRISE_NOT_FOUND", "Enterprise not found")
    expire_stale_holds(db)
    base = db.query(ServiceBooking).filter(ServiceBooking.enterprise_id == enterprise_id)
    if actor.role == "provider":
        base = base.filter(ServiceBooking.provider_user_id == actor.id)
    now = slots.now_utc()
    by_status = dict(base.with_entities(ServiceBooking.status, func.count(ServiceBooking.id)).group_by(ServiceBooking.status).all())
    return {
        "upcoming": base.filter(ServiceBooking.status.in_(("confirmed", "in_progress", "cancellation_requested")), ServiceBooking.starts_at >= now).count(),
        "pending_payment": base.filter(_stage_clause("pending_payment")).count(),
        "change_requests": by_status.get("cancellation_requested", 0),
        "legacy_pending_approval": base.filter(_stage_clause("legacy_pending_approval")).count(),
        "by_status": by_status,
    }


# ---------------------------------------------------------------- availability changes: which existing bookings they touch

def availability_impact(db: Session, actor: Actor, service_id: UUID, changes: dict) -> dict:
    """The upcoming bookings (confirmed, in progress, with a cancellation request, or holding a slot for payment) that a planned change would affect.
    Nothing is saved, cancelled or moved: this is only for the warning before the admin saves. `changes` may hold availability_schedule, blocked_periods,
    max_participants and duration_minutes; what is not sent keeps its current value."""
    from types import SimpleNamespace

    service = db.query(Service).filter(Service.id == service_id, Service.is_deleted.is_(False)).first()
    if service is None:
        raise _err(404, "SERVICE_NOT_FOUND", "Service not found")
    if actor.role not in ("admin", "super_admin") or not _may_manage(db, actor, service):
        raise _err(403, "NOT_ALLOWED", "Only the Enterprise Admin can change a service's availability")
    proposed = SimpleNamespace(
        availability_schedule=changes.get("availability_schedule", service.availability_schedule), blocked_periods=changes.get("blocked_periods", service.blocked_periods),
        max_participants=changes.get("max_participants", service.max_participants), duration=changes.get("duration_minutes") or service.duration, time_zone=service.time_zone,
    )
    tz = slots.tz_of(service)
    now = slots.now_utc()
    rows = (db.query(ServiceBooking).filter(ServiceBooking.service_id == service.id, ServiceBooking.starts_at >= now, slots.holding_clause(now))
            .order_by(ServiceBooking.starts_at, ServiceBooking.created_at).all())
    capacity = slots.capacity_of(proposed)
    seats: dict = defaultdict(int)
    for b in rows:
        seats[b.starts_at] += b.participants or 1
    out = []
    for b in rows:
        start = b.starts_at.replace(tzinfo=timezone.utc).astimezone(tz)
        end = b.ends_at.replace(tzinfo=timezone.utc).astimezone(tz)
        reasons = []
        if slots.is_blocked(proposed, start, end):
            reasons.append("blocked")
        if all(s != start for s, _e in slots.day_slots(proposed, start.date())):
            reasons.append("outside_schedule")
        if seats[b.starts_at] > capacity:
            reasons.append("over_capacity")
        if reasons:
            out.append({"id": b.id, "reference": b.reference or make_reference(b.id), "status": b.status, "stage": stage_of(b), "starts_at": slots.to_local_iso(b.starts_at, tz),
                        "customer_name": b.customer_name, "participants": b.participants, "payment_status": b.payment_status, "reasons": reasons})
    return {"affected_count": len(out), "bookings": out,
            "note": "Saving the change does not cancel or move these bookings. Cancel or reschedule them yourself if needed."}



MANUAL_ROLES = ("admin", "provider", "super_admin")


def _apply_filters(query, *, status=None, service_id=None, provider_id=None, enterprise_id=None, payment_status=None, refund_status=None, source=None,
                   delivery_mode=None, stage=None, q=None, date_from=None, date_to=None, search_enterprise=False):
    """The list filters every booking list shares. The query must already join Service (and Enterprise when search_enterprise)."""
    if status:
        query = query.filter(ServiceBooking.status.in_([s.strip() for s in status.split(",") if s.strip()]))
    if service_id:
        query = query.filter(ServiceBooking.service_id == service_id)
    if provider_id:
        query = query.filter(ServiceBooking.provider_user_id == provider_id)
    if enterprise_id:
        query = query.filter(ServiceBooking.enterprise_id == enterprise_id)
    if payment_status:
        query = query.filter(ServiceBooking.payment_status == payment_status)
    if refund_status:
        query = query.filter(ServiceBooking.refund_status == refund_status)
    if source == "manual":
        query = query.filter(ServiceBooking.created_by_role.in_(MANUAL_ROLES))
    elif source == "customer":
        query = query.filter(or_(ServiceBooking.created_by_role.is_(None), ServiceBooking.created_by_role.notin_(MANUAL_ROLES)))
    if delivery_mode:
        query = query.filter(ServiceBooking.delivery_mode == delivery_mode)
    if stage:
        query = query.filter(_stage_clause(stage))
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        fields = [ServiceBooking.customer_name, ServiceBooking.customer_email, ServiceBooking.customer_phone, ServiceBooking.reference, Service.service_name,
                  ServiceBooking.provider_name]
        if search_enterprise:
            fields.append(Enterprise.business_short_name)
        query = query.filter(or_(*[func.lower(f).like(like) for f in fields]))
    if date_from:
        query = query.filter(ServiceBooking.starts_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.filter(ServiceBooking.starts_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    return query


# ---------------------------------------------------------------- Provider: the bookings assigned to me, across my tenant's enterprises

def list_assigned(db: Session, actor: Actor, *, page: int = 1, page_size: int = 20, when: str | None = None, **filters) -> dict:
    """Only the caller's own appointments: provider_user_id is the caller AND the booking is in the caller's tenant. Never anyone else's."""
    if actor.role != "provider" or actor.tenant_id is None:
        raise _err(403, "PROVIDER_ONLY", "Only a Provider has assigned appointments")
    expire_stale_holds(db)
    query = (db.query(ServiceBooking).join(Service, Service.id == ServiceBooking.service_id)
             .filter(ServiceBooking.provider_user_id == actor.id, ServiceBooking.tenant_id == actor.tenant_id))
    query = _apply_when(_apply_filters(query, **filters), when, slots.now_utc())
    rows, total = _paged(query, page, page_size)
    return {"items": [booking_view(db, b, actor, detail=True) for b in rows], "total": total, "page": page, "page_size": page_size}


# ---------------------------------------------------------------- Super Admin: every enterprise, read only

def _require_super_admin(actor: Actor) -> None:
    if actor.role != "super_admin":
        raise _err(403, "SUPER_ADMIN_ONLY", "Only a Super Admin can see bookings across enterprises")


def list_platform(db: Session, actor: Actor, *, page: int = 1, page_size: int = 20, when: str | None = None, **filters) -> dict:
    _require_super_admin(actor)
    expire_stale_holds(db)
    query = (db.query(ServiceBooking).join(Service, Service.id == ServiceBooking.service_id)
             .outerjoin(Enterprise, Enterprise.id == ServiceBooking.enterprise_id))
    query = _apply_when(_apply_filters(query, search_enterprise=True, **filters), when, slots.now_utc())
    rows, total = _paged(query, page, page_size)
    return {"items": [booking_view(db, b, actor, detail=False) for b in rows], "total": total, "page": page, "page_size": page_size}


def _stage_counts(query) -> dict:
    """Counts per stage (pending is split into pending_payment and legacy_pending_approval), computed in the database."""
    out = {}
    for status, payment, n in (query.with_entities(ServiceBooking.status, ServiceBooking.payment_status, func.count(ServiceBooking.id))
                               .group_by(ServiceBooking.status, ServiceBooking.payment_status).all()):
        key = ("pending_payment" if payment == "unpaid" else "legacy_pending_approval") if status == "pending" else status
        out[key] = out.get(key, 0) + n
    return out


def platform_summary(db: Session, actor: Actor, *, enterprise_id: UUID | None = None, date_from: date | None = None, date_to: date | None = None) -> dict:
    _require_super_admin(actor)
    expire_stale_holds(db)
    query = db.query(ServiceBooking)
    if enterprise_id:
        query = query.filter(ServiceBooking.enterprise_id == enterprise_id)
    if date_from:
        query = query.filter(ServiceBooking.starts_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.filter(ServiceBooking.starts_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    by_stage = _stage_counts(query)
    refunds = dict(query.filter(ServiceBooking.refund_status.isnot(None)).with_entities(ServiceBooking.refund_status, func.count(ServiceBooking.id))
                   .group_by(ServiceBooking.refund_status).all())
    return {
        "total": sum(by_stage.values()),
        "by_stage": by_stage,
        "refunds": refunds,
        "exceptions": {
            "refund_pending": refunds.get("pending", 0),
            "refund_failed": refunds.get("failed", 0),
            "legacy_pending_approval": by_stage.get("legacy_pending_approval", 0),
        },
    }


def service_counts(db: Session, actor: Actor, service_ids: list[UUID]) -> dict:
    """Booking counts per service for the given services (the page of the Services table), each with its counts per stage."""
    _require_super_admin(actor)
    expire_stale_holds(db)
    out = {sid: {"service_id": sid, "total": 0, "by_stage": {}} for sid in service_ids}
    if service_ids:
        rows = (db.query(ServiceBooking.service_id, ServiceBooking.status, ServiceBooking.payment_status, func.count(ServiceBooking.id))
                .filter(ServiceBooking.service_id.in_(service_ids)).group_by(ServiceBooking.service_id, ServiceBooking.status, ServiceBooking.payment_status).all())
        for sid, status, payment, n in rows:
            key = ("pending_payment" if payment == "unpaid" else "legacy_pending_approval") if status == "pending" else status
            entry = out[sid]
            entry["by_stage"][key] = entry["by_stage"].get(key, 0) + n
            entry["total"] += n
    return {"items": list(out.values())}



# ---------------------------------------------------------------- paid online through the payments module (purchase_type service_order)

def confirm_online_payment(db: Session, booking_id: UUID, payment) -> str | None:
    """The gateway confirmed the payment of this booking: paid and confirmed (no approval step). Returns why it could not be fulfilled, else None.
    Runs inside the payment's transaction; the caller commits."""
    booking = db.get(ServiceBooking, booking_id)
    if booking is None:
        return "the booking no longer exists"
    if booking.payment_status == "paid":
        return None
    if booking.status != "pending":
        return f"the booking is {booking.status}"                 # e.g. its hold expired before the money arrived: the payment is flagged for recovery
    now = slots.now_utc()
    booking.payment_status, booking.paid_at, booking.hold_expires_at = "paid", now, None
    _log(db, booking, "paid", None, detail={"amount": booking.amount, "payment_id": str(payment.id), "online": True})
    _move(db, booking, "confirmed", None, "confirmed", "Paid online")
    return None



# ---------------------------------------------------------------- calendar feed (complete for a date range, not paged)

CALENDAR_MAX_DAYS = 62
CALENDAR_MAX_ENTRIES = 3000
CALENDAR_HIDDEN = ("cancelled", "expired")


def calendar(db: Session, actor: Actor, *, scope: str, enterprise_id: UUID | None, date_from: date, date_to: date, tz_name: str | None,
             provider_id: UUID | None = None, service_id: UUID | None = None, status: str | None = None, include_cancelled: bool = False) -> dict:
    """Every service appointment that OVERLAPS the local calendar days date_from..date_to (both inclusive) in `tz_name`: one entry per booking,
    ordered by start then id. Not paged: a range is at most CALENDAR_MAX_DAYS days and CALENDAR_MAX_ENTRIES entries (422 otherwise, never cut short).
    scope = enterprise (Enterprise Admin / Super Admin of that enterprise; a Provider gets only their own) or assigned (the calling Provider)."""
    from zoneinfo import ZoneInfo

    try:
        tz = ZoneInfo(tz_name or slots.DEFAULT_TIME_ZONE)
    except Exception:
        raise _err(422, "INVALID_TIMEZONE", "timezone must be an IANA name such as Asia/Kolkata")
    if date_to < date_from:
        raise _err(422, "INVALID_RANGE", "date_to is before date_from")
    if (date_to - date_from).days + 1 > CALENDAR_MAX_DAYS:
        raise _err(422, "RANGE_TOO_LONG", f"A calendar range is at most {CALENDAR_MAX_DAYS} days", max_days=CALENDAR_MAX_DAYS)
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    expire_stale_holds(db)
    query = db.query(ServiceBooking).join(Service, Service.id == ServiceBooking.service_id).filter(ServiceBooking.starts_at < end, ServiceBooking.ends_at > start)
    if scope == "assigned":
        if actor.role != "provider" or actor.tenant_id is None:
            raise _err(403, "PROVIDER_ONLY", "Only a Provider has assigned appointments")
        query = query.filter(ServiceBooking.provider_user_id == actor.id, ServiceBooking.tenant_id == actor.tenant_id)
    else:
        enterprise = db.get(Enterprise, enterprise_id)
        if enterprise is None or not actor.is_staff or (actor.role != "super_admin" and enterprise.tenant_id != actor.tenant_id):
            raise _err(404, "ENTERPRISE_NOT_FOUND", "Enterprise not found")
        query = query.filter(ServiceBooking.enterprise_id == enterprise_id)
        if actor.role == "provider":
            query = query.filter(ServiceBooking.provider_user_id == actor.id)
    query = _apply_filters(query, status=status, provider_id=provider_id, service_id=service_id)
    if not status and not include_cancelled:
        query = query.filter(ServiceBooking.status.notin_(CALENDAR_HIDDEN))
    total = query.count()
    if total > CALENDAR_MAX_ENTRIES:
        raise _err(422, "TOO_MANY_ENTRIES", f"{total} appointments in this range: choose a shorter range or a filter", total=total, max_entries=CALENDAR_MAX_ENTRIES)
    rows = query.order_by(ServiceBooking.starts_at.asc(), ServiceBooking.id.asc()).all()
    now = slots.now_utc()
    items = []
    for b in rows:
        service = b.service
        items.append({
            "module": "service", "id": b.id, "reference": b.reference or make_reference(b.id), "title": service.service_name, "service_id": b.service_id,
            "starts_at": b.starts_at.replace(tzinfo=timezone.utc).astimezone(tz).isoformat(), "ends_at": b.ends_at.replace(tzinfo=timezone.utc).astimezone(tz).isoformat(),
            "timezone": str(tz), "service_timezone": b.time_zone, "status": b.status, "stage": stage_of(b), "payment_status": b.payment_status,
            "provider_id": b.provider_user_id, "provider_name": b.provider_name, "customer_name": b.customer_name, "participants": b.participants,
            "delivery_mode": b.delivery_mode, "source": source_of(b), "rescheduled": reschedules_accepted(db, b.id) > 0,
            "allowed_statuses": allowed_next(b, actor, now), "detail_path": f"/api/v1/service-bookings/{b.id}",
        })
    return {"items": items, "total": total, "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "timezone": str(tz),
            "range_starts_at": start.replace(tzinfo=timezone.utc).astimezone(tz).isoformat(), "range_ends_at": end.replace(tzinfo=timezone.utc).astimezone(tz).isoformat()}


def reschedules_accepted(db: Session, booking_id) -> int:
    from app.services import service_booking_reschedule as reschedules

    return reschedules.accepted_count(db, booking_id)



# ---------------------------------------------------------------- refunds of bookings paid online (purchase_type service_order)

REFUND_STATUS_FROM_PAYMENTS = {"requested": "pending", "approved": "processing", "processing": "processing", "completed": "completed", "failed": "failed",
                               "rejected": "failed"}


def _online_payment(db: Session, booking: ServiceBooking):
    from app.models.payment_model import Payment

    return (db.query(Payment).filter(Payment.purchase_type == "service_order", Payment.purchase_id == str(booking.id),
                                     Payment.status.in_(("succeeded", "partially_refunded", "refunded"))).order_by(Payment.created_at.desc()).first())


def start_online_refund(db: Session, booking: ServiceBooking) -> None:
    """After a cancellation is committed: send the booking's recorded refund to the gateway when it was paid online. Never undoes the cancellation:
    a refund that fails stays `failed` (Retry: POST /refunds/{id}/retry) and the booking stays cancelled. A booking paid by hand keeps `pending`."""
    if booking.status != "cancelled" or booking.refund_status != "pending" or not booking.refund_amount:
        return
    from decimal import Decimal

    from app.models.payment_model import Refund
    from app.services import currency_service, refund_service, service_fee
    from app.utils.money import quantize

    try:
        payment = _online_payment(db, booking)
        if payment is None:
            return
        # a refundable service fee goes back in the same share as the booking price
        wanted = service_fee.refund_with_fee(payment, Decimal(str(booking.refund_amount)), Decimal(str(booking.amount or 0)))
        wanted = quantize(wanted, currency_service.decimals_for(db, payment.charge_currency))
        amount = min(wanted, refund_service.refundable(db, payment))
        if amount <= 0:
            return
        refund = Refund(payment_id=payment.id, tenant_id=payment.tenant_id, requested_by=None, requested_by_role="system", amount=amount,
                        currency=payment.charge_currency, refund_type="full" if amount >= service_fee.refundable_total(payment) else "partial",
                        reason=f"Booking {booking.reference or booking.id} cancelled", status="approved", destination="original", approved_at=datetime.utcnow(),
                        decided_at=datetime.utcnow(), decided_by="system",
                        sla_due_at=datetime.utcnow() + timedelta(hours=settings.REFUND_SLA_HOURS))
        db.add(refund)
        booking.refund_status = "processing"
        _log(db, booking, "refund_initiated", None, detail={"refund_id": str(refund.id), "amount": float(amount), "payment_id": str(payment.id)})
        db.commit()
        from app.services import payment_notifications

        payment_notifications.notify_refund(refund.id, "approved")          # the customer: refund initiated
        refund_service.process(db, refund)
        db.refresh(booking)
        booking.refund_status = REFUND_STATUS_FROM_PAYMENTS.get(refund.status, booking.refund_status) if booking.refund_status != "completed" else "completed"
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("could not start the refund of booking %s", booking.id)


def live_refund_status(db: Session, booking: ServiceBooking) -> str | None:
    """The booking's refund status, read from the payments module when it was paid online (so a refund completed or failed later at the gateway shows)."""
    if booking.refund_status in (None, "completed") or not booking.paid_at:
        return booking.refund_status
    from app.models.payment_model import Refund

    payment = _online_payment(db, booking)
    if payment is None:
        return booking.refund_status
    refund = db.query(Refund).filter(Refund.payment_id == payment.id).order_by(Refund.created_at.desc()).first()
    return REFUND_STATUS_FROM_PAYMENTS.get(refund.status, booking.refund_status) if refund is not None else booking.refund_status


# ---------------------------------------------------------------- add to calendar (.ics)

def booking_ics(db: Session, actor: Actor, booking_id: UUID) -> tuple[str, str]:
    """An iCalendar file for one booking. The UID never changes and SEQUENCE grows with every reschedule, so importing it again updates the same entry;
    a cancelled booking is exported as STATUS:CANCELLED. The meeting link is not in the file (it opens in the app near the start)."""
    booking = get_for(db, actor, booking_id)
    service = booking.service

    def stamp(value: datetime) -> str:
        return value.strftime("%Y%m%dT%H%M%SZ")

    def esc(text: str | None) -> str:
        return (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

    from app.services import service_booking_reschedule as reschedules

    venue = _venue(service) if booking.delivery_mode in ("in_person", "hybrid") else None
    location = ", ".join(str(v) for v in (venue or {}).values() if isinstance(v, str) and v) if venue else ("Online" if booking.delivery_mode == "virtual" else "")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Invigorate Health//Service bookings//EN", "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "BEGIN:VEVENT",
        f"UID:service-booking-{booking.id}@invigorate", f"SEQUENCE:{reschedules.accepted_count(db, booking.id)}", f"DTSTAMP:{stamp(datetime.utcnow())}",
        f"DTSTART:{stamp(booking.starts_at)}", f"DTEND:{stamp(booking.ends_at)}", f"SUMMARY:{esc(service.service_name)}",
        f"DESCRIPTION:{esc('Booking ' + (booking.reference or str(booking.id)) + (' with ' + booking.provider_name if booking.provider_name else ''))}",
        f"LOCATION:{esc(location)}", f"STATUS:{'CANCELLED' if booking.status in ('cancelled', 'expired') else 'CONFIRMED'}", "END:VEVENT", "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n", f"booking-{booking.reference or booking.id}.ics"
