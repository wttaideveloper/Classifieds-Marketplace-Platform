"""Service booking notifications (push + in-app feed, through the platform pipeline), and the reminder / hold-expiry scheduler.

Customer categories (docs/service-bookings.md has the payloads):
    service_booking_pending_approval       legacy: only for bookings made before approval was retired
    service_booking_confirmed              confirmed (automatically, after payment, or by an admin)
    service_booking_cancelled              cancelled (by the customer, or approved / done by staff)
    service_booking_cancellation_rejected  the admin did not approve a cancellation request
    service_booking_reminder               24 h and 1 h before the start (SERVICE_BOOKING_REMINDER_HOURS)
    service_booking_completed              marked completed
    service_booking_no_show                marked no-show
    service_booking_expired                the payment hold ran out
    service_booking_payment_due            a paid booking was made: pay before hold_expires_at
    service_booking_meeting_available      the joining window opened (customer and provider; the link is in the booking, not the push)
    service_booking_meeting_updated        the service's meeting details changed (customer and provider of upcoming online bookings)
    service_booking_provider_reminder      the provider's 24 h / 1 h reminder
Staff (the service's provider and the enterprise's admins; web / admin app):
    service_booking_new                    a new confirmed appointment (provider and admins; a manual booking: the provider only)
    service_booking_cancellation_requested a customer asked to cancel
    service_booking_cancelled              a customer cancelled (provider and admins), or the clinic cancelled (the provider)

`data` is a flat map of strings: category, booking_id, service_id, service_name, entity_type = "service_booking", entity_id, starts_at (ISO-8601 with the
service's UTC offset), delivery_mode, status. A free-text `reason` is in the in-app feed only, never in the push. Everything here is best effort and runs after
the change is saved: a problem sending never fails the API call.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.services import notification_idempotency
from app.services import service_booking_slots as slots

logger = logging.getLogger(__name__)


def _when(booking, service) -> str:
    return booking.starts_at.replace(tzinfo=timezone.utc).astimezone(slots.tz_of(service)).strftime("%a %d %b, %H:%M")


def payload(booking, service, category: str, **extra) -> dict[str, str]:
    data = {
        "category": category, "booking_id": booking.id, "booking_reference": getattr(booking, "reference", None), "service_id": booking.service_id,
        "service_name": getattr(service, "service_name", None),
        "entity_type": "service_booking", "entity_id": booking.id, "starts_at": slots.to_local_iso(booking.starts_at, slots.tz_of(service)),
        "delivery_mode": booking.delivery_mode, "status": booking.status, **extra,
    }
    return {k: str(v) for k, v in data.items() if v is not None and v != ""}


def _deliver(db: Session, *, users, category: str, title: str, body: str, data: dict, key: str, tenant_id=None) -> bool:
    ids = []
    for u in dict.fromkeys(users or []):
        try:
            ids.append(UUID(str(u)))
        except (ValueError, TypeError):
            continue
    if not ids:
        return False
    try:
        if not notification_idempotency.claim(db, key):
            return False
        from app.services.notification_service import create_automatic_notification

        create_automatic_notification(db, title=title, message=body, category=category, user_ids=ids, tenant_id=tenant_id, metadata=data, channels=["in_app", "push"])
        return True
    except Exception:
        logger.exception("service booking notification %s failed", category)
        try:
            db.rollback()
            notification_idempotency.release(db, key)
        except Exception:
            pass
        return False


def _stamp(booking) -> str:
    return (booking.updated_at or datetime.utcnow()).replace(microsecond=0).isoformat()


def to_customer(db: Session, booking, service, category: str, title: str, body: str, *, reason: str | None = None) -> bool:
    if not booking.customer_user_id:
        return False
    data = payload(booking, service, category, **({"reason": reason} if reason else {}))
    return _deliver(db, users=[booking.customer_user_id], category=category, title=title, body=body, data=data, tenant_id=booking.tenant_id,
                    key=f"service_booking:{booking.id}:{category}:{_stamp(booking)}")


def to_staff(db: Session, booking, service, category: str, title: str, body: str, *, reason: str | None = None, access_token: str | None = None,
             admins: bool = True, provider: bool = True, also: tuple = ()) -> bool:
    """The service's provider and (unless admins=False) the enterprise's admins. Finding the admins is an identity-service lookup that needs the caller's bearer
    token (the customer who booked or cancelled): without it the lookup fails and only the provider is told, so every caller passes the token it has."""
    users = [booking.provider_user_id] if booking.provider_user_id and provider else []
    users += [u for u in also if u]                  # someone we already know, whether or not the admin lookup works
    if not admins:
        if not users:
            return False
        data = payload(booking, service, category, **({"reason": reason} if reason else {}))
        return _deliver(db, users=users, category=category, title=title, body=body, data=data, tenant_id=booking.tenant_id,
                        key=f"service_booking_provider:{booking.id}:{category}:{_stamp(booking)}")
    try:
        from app.services.event_notification_service import resolve_enterprise_admin_user_ids

        found, _tenant = resolve_enterprise_admin_user_ids(db, service, access_token=access_token)
        if not found:
            logger.warning("service booking %s: no Enterprise Admin found to notify (token supplied: %s)", booking.id, bool(access_token))
        users += [str(u) for u in found]
    except Exception:
        logger.warning("could not list the admins of service %s (token supplied: %s)", booking.service_id, bool(access_token), exc_info=True)
    data = payload(booking, service, category, **({"reason": reason} if reason else {}))
    return _deliver(db, users=users, category=category, title=title, body=body, data=data, tenant_id=booking.tenant_id,
                    key=f"service_booking_staff:{booking.id}:{category}:{_stamp(booking)}")


# ---- what each change tells people --------------------------------------------------------------------------------------------------

def _manual(booking) -> bool:
    return booking.created_by_role in ("admin", "provider", "super_admin")


def booking_created(db: Session, booking, service, access_token: str | None = None) -> None:
    """A confirmed booking: the customer, the assigned provider and (for a booking the customer made) the enterprise's admins. A pending-payment booking: nobody yet."""
    name = service.service_name
    if booking.status == "confirmed":
        if _manual(booking):
            enterprise = getattr(getattr(service, "enterprise", None), "business_short_name", None) or "The clinic"
            to_customer(db, booking, service, "service_booking_confirmed", "Appointment booked", f"{enterprise} has booked {name} for you on {_when(booking, service)}.")
            to_staff(db, booking, service, "service_booking_new", "New appointment", f"You have a new appointment for {name} on {_when(booking, service)}.", admins=False)
        else:
            to_customer(db, booking, service, "service_booking_confirmed", "Booking confirmed", f"Your booking for {name} is confirmed for {_when(booking, service)}.")
            to_staff(db, booking, service, "service_booking_new", "New appointment", f"A new appointment has been booked for {name} on {_when(booking, service)}.",
                     access_token=access_token)
    elif booking.status == "pending" and booking.payment_status == "unpaid" and booking.hold_expires_at is not None:
        payment_due(db, booking, service)
    elif booking.status == "pending" and booking.payment_status != "unpaid":
        to_customer(db, booking, service, "service_booking_pending_approval", "Booking received", f"Your booking for {name} on {_when(booking, service)} is waiting for approval.")
        to_staff(db, booking, service, "service_booking_new", "New service booking", f"A booking for {name} on {_when(booking, service)} needs your approval.",
                 access_token=access_token)


def booking_paid(db: Session, booking, service, access_token: str | None = None) -> None:
    if booking.status == "confirmed":
        booking_created(db, booking, service, access_token)
    else:
        to_customer(db, booking, service, "service_booking_pending_approval", "Booking received", f"Your booking for {service.service_name} is paid and waiting for approval.")
        to_staff(db, booking, service, "service_booking_new", "New service booking", f"A paid booking for {service.service_name} on {_when(booking, service)} needs your approval.",
                 access_token=access_token)


def booking_confirmed(db: Session, booking, service) -> None:
    to_customer(db, booking, service, "service_booking_confirmed", "Booking confirmed", f"Your booking for {service.service_name} is confirmed for {_when(booking, service)}.")


def booking_cancelled(db: Session, booking, service, *, by_customer: bool, access_token: str | None = None) -> None:
    to_customer(db, booking, service, "service_booking_cancelled", "Booking cancelled", f"Your booking for {service.service_name} on {_when(booking, service)} was cancelled.",
                reason=booking.cancel_reason)
    if by_customer:
        to_staff(db, booking, service, "service_booking_cancelled", "Booking cancelled", f"A customer cancelled the booking for {service.service_name} on {_when(booking, service)}.",
                 access_token=access_token)
    else:                    # the clinic cancelled: the assigned provider is told too (the admins did it themselves)
        to_staff(db, booking, service, "service_booking_cancelled", "Appointment cancelled", f"The appointment for {service.service_name} on {_when(booking, service)} was cancelled.",
                 admins=False)


def payment_expired(db: Session, booking, service) -> None:
    to_customer(db, booking, service, "service_booking_expired", "Booking expired",
                f"Your booking for {service.service_name} has expired because payment was not completed. Please book again.")


def cancellation_requested(db: Session, booking, service, access_token: str | None = None) -> None:
    to_staff(db, booking, service, "service_booking_cancellation_requested", "Cancellation requested",
             f"A customer asked to cancel the booking for {service.service_name} on {_when(booking, service)}.", reason=booking.cancel_reason, access_token=access_token)


def cancellation_rejected(db: Session, booking, service) -> None:
    to_customer(db, booking, service, "service_booking_cancellation_rejected", "Cancellation not approved",
                f"Your request to cancel the booking for {service.service_name} was not approved.", reason=booking.decision_reason)


def completed(db: Session, booking, service) -> None:
    to_customer(db, booking, service, "service_booking_completed", "Booking completed", f"Thank you for visiting {service.service_name}.")


def no_show(db: Session, booking, service) -> None:
    to_customer(db, booking, service, "service_booking_no_show", "Booking marked as missed", f"You did not attend your booking for {service.service_name} on {_when(booking, service)}.")


# ---- scheduler: reminders and unpaid holds ----------------------------------------------------------------------------------------------

def reminder_hours() -> list[int]:
    hours = {int(p) for p in str(settings.SERVICE_BOOKING_REMINDER_HOURS or "").replace(" ", "").split(",") if p.isdigit() and int(p) > 0}
    return sorted(hours, reverse=True)


def due_step(remaining: timedelta, hours: list[int]) -> int | None:
    """The smallest reminder step still ahead (24 h out -> 24, 40 min out -> 1), None when it has started or is further away than every step."""
    if remaining <= timedelta(0):
        return None
    for step in sorted(hours):
        if remaining <= timedelta(hours=step):
            return step
    return None


def send_due_reminders(db: Session, now: datetime | None = None) -> int:
    """One scheduler tick: a reminder per confirmed booking per step, claimed first so it goes out once however many workers run."""
    from app.models.service_booking_model import ServiceBooking

    hours = reminder_hours()
    if not hours:
        return 0
    now = now or slots.now_utc()
    sent = 0
    rows = db.query(ServiceBooking).filter(ServiceBooking.status == "confirmed", ServiceBooking.starts_at > now,
                                           ServiceBooking.starts_at <= now + timedelta(hours=max(hours))).all()
    for booking in rows:
        step = due_step(booking.starts_at - now, hours)
        if step is None or not booking.customer_user_id:
            continue
        service = booking.service
        data = payload(booking, service, "service_booking_reminder", kind=f"{step}h")
        if _deliver(db, users=[booking.customer_user_id], category="service_booking_reminder", title="Booking reminder",
                    body=f"{service.service_name} starts at {_when(booking, service)}.", data=data, tenant_id=booking.tenant_id,
                    key=f"service_booking_reminder:{booking.id}:{step}h:{booking.starts_at.isoformat()}"):
            sent += 1
        if booking.provider_user_id:            # the assigned provider gets the same reminders for their appointments
            _deliver(db, users=[booking.provider_user_id], category="service_booking_provider_reminder", title="Upcoming appointment",
                     body=f"Your next appointment, {service.service_name}, starts at {_when(booking, service)}.",
                     data=payload(booking, service, "service_booking_provider_reminder", kind=f"{step}h"), tenant_id=booking.tenant_id,
                     key=f"service_booking_provider_reminder:{booking.id}:{step}h:{booking.starts_at.isoformat()}")
    return sent


def _loop(interval: int) -> None:
    from app.db.database import SessionLocal
    from app.services import service_booking_service as bookings

    while True:
        try:
            with SessionLocal() as db:
                bookings.expire_stale_holds(db)
                count = send_due_reminders(db)
                count += send_meeting_available(db)
            if count:
                logger.info("service booking reminders sent: %s", count)
        except Exception:
            logger.exception("service booking tick failed")
        time.sleep(interval)


def start_scheduler() -> threading.Thread | None:
    """Started from app startup, like the Training reminders (no Celery beat here); every worker may run it, reminders are claimed."""
    if not settings.service_booking_reminders_enabled:
        return None
    thread = threading.Thread(target=_loop, args=(settings.SERVICE_BOOKING_REMINDER_INTERVAL_SECONDS,), name="service-booking-reminders", daemon=True)
    thread.start()
    logger.info("Service booking scheduler started (every %ss)", settings.SERVICE_BOOKING_REMINDER_INTERVAL_SECONDS)
    return thread



def reschedule_event(db: Session, booking, service, r, event: str, access_token: str | None = None) -> None:
    """requested (customer -> admins), proposed (admin -> customer), accepted (both sides and the provider), declined / withdrawn / expired (the other side)."""
    name, tz = service.service_name, slots.tz_of(service)
    new_when = r.new_starts_at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%a %d %b, %H:%M")
    customer_side = r.kind == "customer_request"
    proposer = () if customer_side else (r.requested_by,)      # the admin who proposed hears the answer even when it came without a sign-in
    if event == "requested":
        to_staff(db, booking, service, "service_booking_reschedule_requested", "Reschedule requested",
                 f"A customer asked to move {name} on {_when(booking, service)} to {new_when}.", reason=r.reason, access_token=access_token, provider=False)
    elif event == "proposed":
        to_customer(db, booking, service, "service_booking_reschedule_proposed", "New time proposed",
                    f"The clinic proposed a new time for {name}: {new_when}. Please accept or decline.", reason=r.reason)
    elif event == "accepted":
        to_customer(db, booking, service, "service_booking_rescheduled", "Appointment rescheduled", f"Your appointment for {name} is now on {new_when}.")
        to_staff(db, booking, service, "service_booking_rescheduled", "Appointment rescheduled", f"The appointment for {name} is now on {new_when}.",
                 access_token=access_token, admins=not customer_side, also=proposer)     # the customer accepted an admin's proposal: the admins are told too
    elif event in ("declined", "withdrawn", "expired"):
        title = {"declined": "Reschedule declined", "withdrawn": "Reschedule withdrawn", "expired": "Reschedule expired"}[event]
        text = f"The request to move {name} to {new_when} is closed. The original appointment on {_when(booking, service)} stays as it is."
        tell_customer = (customer_side and event in ("declined", "expired")) or (not customer_side and event in ("withdrawn", "expired"))
        if tell_customer:
            to_customer(db, booking, service, f"service_booking_reschedule_{event}", title, text, reason=r.decision_reason)
        else:
            to_staff(db, booking, service, f"service_booking_reschedule_{event}", title, text, reason=r.decision_reason, access_token=access_token, provider=False,
                     also=proposer)



# ---- payment deadline, meeting links -----------------------------------------------------------------------------------------------------

def payment_due(db: Session, booking, service) -> None:
    """A paid booking holds its slot until hold_expires_at: tell the customer the deadline (sent once, when the booking is made)."""
    deadline = booking.hold_expires_at.replace(tzinfo=timezone.utc).astimezone(slots.tz_of(service)).strftime("%H:%M")
    _deliver(db, users=[booking.customer_user_id] if booking.customer_user_id else [], category="service_booking_payment_due", title="Complete your payment",
             body=f"Complete payment before {deadline} to confirm your booking for {service.service_name}.",
             data=payload(booking, service, "service_booking_payment_due", hold_expires_at=slots.to_local_iso(booking.hold_expires_at, slots.tz_of(service))),
             tenant_id=booking.tenant_id, key=f"service_booking_payment_due:{booking.id}:{booking.hold_expires_at.isoformat()}")


def send_meeting_available(db: Session, now: datetime | None = None) -> int:
    """When the joining window of a confirmed online appointment opens (SERVICE_BOOKING_JOIN_MINUTES_BEFORE), tell the customer and the provider once.
    The link itself is never in the notification: it opens in the booking detail."""
    from app.models.service_booking_model import ServiceBooking

    now = now or slots.now_utc()
    window = timedelta(minutes=settings.SERVICE_BOOKING_JOIN_MINUTES_BEFORE)
    rows = db.query(ServiceBooking).filter(ServiceBooking.status.in_(("confirmed", "in_progress")), ServiceBooking.delivery_mode.in_(("virtual", "hybrid")),
                                           ServiceBooking.starts_at <= now + window, ServiceBooking.ends_at > now).all()
    sent = 0
    for booking in rows:
        service = booking.service
        if not getattr(service, "meeting_url", None):
            continue
        users = [u for u in (booking.customer_user_id, booking.provider_user_id) if u]
        if users and _deliver(db, users=users, category="service_booking_meeting_available", title="Your session is ready to join",
                              body=f"You can now join {service.service_name}. Open the booking to join.",
                              data=payload(booking, service, "service_booking_meeting_available"), tenant_id=booking.tenant_id,
                              key=f"service_booking_meeting_available:{booking.id}:{booking.starts_at.isoformat()}"):
            sent += 1
    return sent


def meeting_updated(db: Session, service) -> int:
    """A service's meeting link, passcode or instructions changed: tell the customers (and the provider) of its upcoming online appointments."""
    from app.models.service_booking_model import ServiceBooking

    now = slots.now_utc()
    rows = db.query(ServiceBooking).filter(ServiceBooking.service_id == service.id, ServiceBooking.status.in_(("confirmed", "in_progress")),
                                           ServiceBooking.delivery_mode.in_(("virtual", "hybrid")), ServiceBooking.ends_at > now).all()
    stamp = now.replace(microsecond=0).isoformat()
    for booking in rows:
        users = [u for u in (booking.customer_user_id, booking.provider_user_id) if u]
        if users:
            _deliver(db, users=users, category="service_booking_meeting_updated", title="Online session details updated",
                     body=f"The joining details of {service.service_name} on {_when(booking, service)} have changed. Open the booking to see them.",
                     data=payload(booking, service, "service_booking_meeting_updated"), tenant_id=booking.tenant_id,
                     key=f"service_booking_meeting_updated:{booking.id}:{stamp}")
    return len(rows)
