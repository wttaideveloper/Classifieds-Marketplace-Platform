"""Service booking rescheduling (docs/service-bookings-rescheduling.md).

A customer *requests* a new time (the Enterprise Admin accepts or declines); an Enterprise Admin *proposes* one (the customer accepts or declines). Either
side may withdraw its own. Rules (values are settings):

* only a `confirmed` booking, of the same service, at the price already booked (no payment or refund change);
* at least SERVICE_BOOKING_RESCHEDULE_MIN_NOTICE_MINUTES (120) before the ORIGINAL start when it is created; an open one is not invalidated later;
* at most SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED (2) accepted per booking; declined, withdrawn, expired and closed ones do not count;
* one pending at a time per booking (a partial unique index too);
* the new slot passes the same checks as a booking (schedule, blocked periods, notice window, capacity, the provider's other bookings) when it is created
  and again when it is accepted, and is HELD meanwhile: a request for SERVICE_BOOKING_RESCHEDULE_REQUEST_HOLD_MINUTES (24 h), a proposal for
  SERVICE_BOOKING_RESCHEDULE_PROPOSAL_HOLD_MINUTES (30 min), never past the original start (whichever comes first);
* the booking keeps its original time and seat until acceptance, which moves the same booking (id, reference, payments and history kept);
* a cancellation request, a cancellation or attendance closes an open one and frees its held slot.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.service_booking_model import ServiceBooking, ServiceBookingReschedule
from app.models.service_model import Service
from app.services import service_booking_slots as slots

KINDS = ("customer_request", "admin_proposal")


def _svc():
    from app.services import service_booking_service

    return service_booking_service


def _err(status: int, code: str, message: str, **extra):
    return _svc()._err(status, code, message, **extra)


def _minutes(name: str) -> timedelta:
    return timedelta(minutes=max(int(getattr(settings, name)), 0))


# ---------------------------------------------------------------- lookups

def open_for(db: Session, booking_id) -> ServiceBookingReschedule | None:
    return db.query(ServiceBookingReschedule).filter(ServiceBookingReschedule.booking_id == booking_id, ServiceBookingReschedule.status == "pending").first()


def accepted_count(db: Session, booking_id) -> int:
    return db.query(func.count(ServiceBookingReschedule.id)).filter(ServiceBookingReschedule.booking_id == booking_id,
                                                                     ServiceBookingReschedule.status == "accepted").scalar() or 0


def view(r: ServiceBookingReschedule, tz) -> dict:
    iso = lambda v: slots.to_local_iso(v, tz)
    return {"id": r.id, "booking_id": r.booking_id, "kind": r.kind, "status": r.status, "old_starts_at": iso(r.old_starts_at), "old_ends_at": iso(r.old_ends_at),
            "new_starts_at": iso(r.new_starts_at), "new_ends_at": iso(r.new_ends_at), "reason": r.reason, "decision_reason": r.decision_reason,
            "requested_by_role": r.requested_by_role, "decided_by_role": r.decided_by_role, "hold_expires_at": iso(r.hold_expires_at),
            "created_at": iso(r.created_at), "decided_at": iso(r.decided_at)}


def _who(actor, booking: ServiceBooking, db: Session) -> str | None:
    """customer (the booking's own customer), admin (an Enterprise Admin who manages it) or None. Providers and Super Admins take no part."""
    if actor.role == "customer" and booking.customer_user_id == actor.id:
        return "customer"
    if actor.role == "admin" and _svc()._may_manage(db, actor, booking.service):
        return "admin"
    return None


def eligibility(db: Session, booking: ServiceBooking, actor, now: datetime | None = None) -> tuple[bool, str | None]:
    """Can this caller start a reschedule of this booking now: (yes, None) or (no, why)."""
    now = now or slots.now_utc()
    if _who(actor, booking, db) is None:
        return False, None
    if booking.status != "confirmed":
        return False, "Only a confirmed booking can be rescheduled"
    if now > booking.starts_at - _minutes("SERVICE_BOOKING_RESCHEDULE_MIN_NOTICE_MINUTES"):
        return False, f"Rescheduling closes {int(settings.SERVICE_BOOKING_RESCHEDULE_MIN_NOTICE_MINUTES) // 60} hours before the appointment"
    if accepted_count(db, booking.id) >= int(settings.SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED):
        return False, f"This booking has already been rescheduled {settings.SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED} times"
    if open_for(db, booking.id) is not None:
        return False, "A rescheduling request is already waiting for an answer"
    return True, None


# ---------------------------------------------------------------- the slot

def _check_slot(db: Session, booking: ServiceBooking, service: Service, new_utc: datetime, now: datetime, *, exclude_reschedule_id=None):
    if new_utc == booking.starts_at:
        raise _err(422, "SAME_TIME", "Choose a different time from the current one")
    if new_utc <= now:
        raise _err(409, "SLOT_IN_THE_PAST", "That time has passed")
    reason = slots.bookable_reason(service)
    if reason:
        raise _err(409, "SERVICE_NOT_BOOKABLE", reason)
    slot = slots.find_slot(db, service, new_utc, now, exclude_booking_id=booking.id, exclude_reschedule_id=exclude_reschedule_id)
    if slot is None:
        raise _err(422, "SLOT_NOT_OFFERED", "That time is not one of the service's bookable slots")
    if slot.reason == "blocked":
        raise _err(409, "SLOT_BLOCKED", "The clinic is not available at that time")
    if slot.reason in ("too_soon", "too_far"):
        raise _err(409, "SLOT_NOT_BOOKABLE", "That time is too soon or too far ahead to book", slot_reason=slot.reason)
    if slot.reason == "provider_busy":
        raise _err(409, "PROVIDER_UNAVAILABLE", "The provider is booked at that time")
    if slot.reason == "full" or (booking.participants or 1) > slot.available_seats:
        raise _err(409, "SLOT_FULL", "That slot is full", available_seats=slot.available_seats)
    return slot


def _lock_service(db: Session, booking: ServiceBooking) -> Service:
    service = db.query(Service).filter(Service.id == booking.service_id).with_for_update().first()     # one allocation at a time per service
    if service is None:
        raise _err(404, "SERVICE_NOT_FOUND", "Service not found")
    return service


# ---------------------------------------------------------------- create, decide

def create(db: Session, actor, booking_id: UUID, kind: str, new_starts_at: str, reason: str | None,
           request_base: str | None = None) -> ServiceBookingReschedule:
    svc = _svc()
    svc.expire_stale_holds(db)                                      # before the lock: it commits
    booking = svc.get_for(db, actor, booking_id)
    who = _who(actor, booking, db)
    if actor.role == "super_admin":
        svc._read_only(actor)
    if (kind == "customer_request" and who != "customer") or (kind == "admin_proposal" and who != "admin"):
        raise _err(403, "NOT_ALLOWED", "Customers request a new time for their own booking; the business's Enterprise Admin proposes one")
    reason = " ".join((reason or "").split()) or None
    if kind == "admin_proposal" and (not reason or len(reason) < 3):
        raise _err(422, "REASON_REQUIRED", "Tell the customer why (at least 3 characters)")
    service = _lock_service(db, booking)
    now = slots.now_utc()
    ok, why = eligibility(db, booking, actor, now)
    if not ok:
        code = ("RESCHEDULE_NOT_ALLOWED" if booking.status != "confirmed" else "RESCHEDULE_ALREADY_OPEN" if open_for(db, booking.id)
                else "RESCHEDULE_LIMIT_REACHED" if accepted_count(db, booking.id) >= int(settings.SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED) else "RESCHEDULE_TOO_LATE")
        raise _err(409, code, why)
    try:
        new_utc = slots.parse_aware(new_starts_at)
    except ValueError as exc:
        raise _err(422, "INVALID_STARTS_AT", str(exc))
    _check_slot(db, booking, service, new_utc, now)
    from app.services import reschedule_email

    hold = _minutes("SERVICE_BOOKING_RESCHEDULE_REQUEST_HOLD_MINUTES" if kind == "customer_request"
                    else "SERVICE_BOOKING_RESCHEDULE_EMAIL_PROPOSAL_HOLD_MINUTES" if reschedule_email.wanted(booking)     # e-mail is read later than a push
                    else "SERVICE_BOOKING_RESCHEDULE_PROPOSAL_HOLD_MINUTES")
    r = ServiceBookingReschedule(
        booking_id=booking.id, service_id=booking.service_id, provider_user_id=booking.provider_user_id, kind=kind, status="pending",
        old_starts_at=booking.starts_at, old_ends_at=booking.ends_at, new_starts_at=new_utc, new_ends_at=new_utc + (booking.ends_at - booking.starts_at),
        participants=booking.participants or 1, reason=reason, requested_by=actor.id, requested_by_role=actor.role,
        hold_expires_at=min(now + hold, booking.starts_at),                     # never past the original start
    )
    db.add(r)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _err(409, "RESCHEDULE_ALREADY_OPEN", "A rescheduling request is already waiting for an answer")
    booking.updated_at = now
    tz = slots.tz_of(service)
    svc._log(db, booking, "reschedule_requested" if kind == "customer_request" else "reschedule_proposed", actor, from_status=booking.status,
             to_status=booking.status, reason=reason, detail={"reschedule_id": str(r.id), "from": slots.to_local_iso(r.old_starts_at, tz),
                                                              "to": slots.to_local_iso(r.new_starts_at, tz)})
    db.commit()
    db.refresh(r)
    from app.services import service_booking_notifications as notify

    notify.reschedule_event(db, booking, service, r, "requested" if kind == "customer_request" else "proposed", access_token=actor.token)
    if kind == "admin_proposal":
        reschedule_email.send_proposal(booking, service, r, request_base)
    return r


def decide(db: Session, actor, reschedule_id: UUID, decision: str, reason: str | None) -> ServiceBookingReschedule:
    """accept | decline (the other side) or withdraw (the side that made it)."""
    svc = _svc()
    svc.expire_stale_holds(db)
    r = db.get(ServiceBookingReschedule, reschedule_id)
    if r is None:
        raise _err(404, "RESCHEDULE_NOT_FOUND", "Rescheduling request not found")
    booking = svc.get_for(db, actor, r.booking_id)                 # someone who cannot see the booking gets 404
    if actor.role == "super_admin":
        svc._read_only(actor)
    who = _who(actor, booking, db)
    maker = "customer" if r.kind == "customer_request" else "admin"
    if who is None or (decision == "withdraw" and who != maker) or (decision in ("accept", "decline") and who == maker):
        raise _err(403, "NOT_ALLOWED", "Only the other side accepts or declines; only the side that made it withdraws it")
    return _decide(db, actor, booking, r, decision, reason)


def answer_by_link(db: Session, reschedule_id: UUID, decision: str) -> ServiceBookingReschedule:
    """accept | decline from the signed link e-mailed to the booking's customer (app/services/reschedule_email.py checks the link)."""
    svc = _svc()
    svc.expire_stale_holds(db)
    r = db.get(ServiceBookingReschedule, reschedule_id)
    if r is None or r.kind != "admin_proposal" or decision not in ("accept", "decline"):
        raise _err(404, "RESCHEDULE_NOT_FOUND", "Rescheduling request not found")
    booking = r_booking(db, r)
    customer = svc.Actor(id=booking.customer_user_id, role="customer", name=booking.customer_name, email=booking.customer_email)
    return _decide(db, customer, booking, r, decision, "Answered from the e-mail link")


def _decide(db: Session, actor, booking: ServiceBooking, r: ServiceBookingReschedule, decision: str, reason: str | None) -> ServiceBookingReschedule:
    svc = _svc()
    if r.status == "expired":
        raise _err(409, "RESCHEDULE_EXPIRED", "This rescheduling request has expired")
    if r.status != "pending":
        raise _err(409, "RESCHEDULE_NOT_PENDING", f"This rescheduling request is already {r.status}")
    reason = " ".join((reason or "").split()) or None
    now = slots.now_utc()
    tz = slots.tz_of(booking.service)
    from app.services import service_booking_notifications as notify

    if decision == "accept":
        service = _lock_service(db, booking)
        db.refresh(r)
        if r.hold_expires_at <= now:
            _finish(db, r, booking, "expired", None, "This rescheduling request expired", now)
            db.commit()
            raise _err(409, "RESCHEDULE_EXPIRED", "This rescheduling request has expired")
        if booking.status != "confirmed":
            raise _err(409, "RESCHEDULE_NOT_ALLOWED", "Only a confirmed booking can be rescheduled")
        _check_slot(db, booking, service, r.new_starts_at, now, exclude_reschedule_id=r.id)       # checked again: the allocation is final now
        old = booking.starts_at
        booking.starts_at, booking.ends_at, booking.updated_at = r.new_starts_at, r.new_ends_at, now
        r.status, r.decided_by, r.decided_by_role, r.decided_at, r.decision_reason = "accepted", actor.id, actor.role, now, reason
        svc._log(db, booking, "rescheduled", actor, from_status="confirmed", to_status="confirmed", reason=reason,
                 detail={"reschedule_id": str(r.id), "from": slots.to_local_iso(old, tz), "to": slots.to_local_iso(r.new_starts_at, tz), "kind": r.kind})
        db.commit()
        db.refresh(r)
        notify.reschedule_event(db, booking, service, r, "accepted", access_token=actor.token)
        from app.services import service_meetings

        service_meetings.on_rescheduled(db, booking, old)          # the meeting moves with the appointment (same link where the provider allows)
        from app.services import scheduling_sync

        scheduling_sync.booking_changed(booking.id)                # calendar entry moved; the customer's invitation updated (next SEQUENCE)
        return r
    _finish(db, r, booking, "declined" if decision == "decline" else "withdrawn", actor, reason, now)
    db.commit()
    db.refresh(r)
    notify.reschedule_event(db, booking, booking.service, r, r.status, access_token=actor.token)
    return r


def _finish(db: Session, r: ServiceBookingReschedule, booking: ServiceBooking, status: str, actor, reason: str | None, now: datetime) -> None:
    r.status, r.decided_at, r.decision_reason = status, now, reason
    if actor is not None:
        r.decided_by, r.decided_by_role = actor.id, actor.role
    booking.updated_at = now
    _svc()._log(db, booking, f"reschedule_{status}", actor, from_status=booking.status, to_status=booking.status, reason=reason,
                detail={"reschedule_id": str(r.id)})


def close_open(db: Session, booking: ServiceBooking, why: str) -> None:
    """The booking left `confirmed` (cancellation request, cancellation, attendance): an open reschedule is closed and its held slot freed.
    Called inside the caller's transaction; the caller commits."""
    r = open_for(db, booking.id)
    if r is not None:
        _finish(db, r, booking, "closed", None, why, slots.now_utc())


def expire_stale(db: Session, now: datetime | None = None) -> int:
    """Pending reschedules past their hold expire: the held slot is freed and the booking keeps its time."""
    now = now or slots.now_utc()
    rows = db.query(ServiceBookingReschedule).filter(ServiceBookingReschedule.status == "pending", ServiceBookingReschedule.hold_expires_at <= now).all()
    for r in rows:
        _finish(db, r, r_booking(db, r), "expired", None, "Nobody answered in time", now)
    if rows:
        db.commit()
        from app.services import service_booking_notifications as notify

        for r in rows:
            booking = r_booking(db, r)
            notify.reschedule_event(db, booking, booking.service, r, "expired")
    return len(rows)


def r_booking(db: Session, r: ServiceBookingReschedule) -> ServiceBooking:
    return db.get(ServiceBooking, r.booking_id)


def list_for(db: Session, actor, booking_id: UUID) -> list[dict]:
    booking = _svc().get_for(db, actor, booking_id)
    tz = slots.tz_of(booking.service)
    rows = (db.query(ServiceBookingReschedule).filter(ServiceBookingReschedule.booking_id == booking.id)
            .order_by(ServiceBookingReschedule.created_at.desc()).all())
    return [view(r, tz) for r in rows]
