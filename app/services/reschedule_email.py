"""A proposed new time, sent by e-mail to a customer who was booked by the business (often without an app account), with links to accept or decline.

The link is signed, ends when the proposal's hold does, and can answer only that one proposal. Opening it changes nothing (mail scanners open links):
the customer confirms on the page, which sends a POST. Once answered, withdrawn, closed or expired the same link only says so.
"""
from __future__ import annotations

import calendar
import hashlib
import hmac
import logging
import threading
from datetime import datetime, timezone
from html import escape
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.service_booking_model import ServiceBooking, ServiceBookingReschedule
from app.services import service_booking_slots as slots

logger = logging.getLogger(__name__)

PATH = "/api/v1/service-bookings/reschedules/respond"


def wanted(booking: ServiceBooking) -> bool:
    """Booked by the business, or for someone with no account: the app notification may never reach them."""
    return bool(booking.customer_email) and (booking.customer_user_id is None or booking.created_by_role in ("admin", "provider", "super_admin"))


def _signature(reschedule_id, expires: int) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"reschedule-email:{reschedule_id}:{expires}".encode(), hashlib.sha256).hexdigest()


def make_token(r: ServiceBookingReschedule) -> str:
    expires = calendar.timegm(r.hold_expires_at.timetuple())
    return f"{r.id}.{expires}.{_signature(r.id, expires)}"


def read_token(token: str) -> UUID | None:
    """The proposal a genuine link that has not expired points to."""
    try:
        raw_id, raw_expires, signature = str(token or "").split(".")
        reschedule_id, expires = UUID(raw_id), int(raw_expires)
    except ValueError:
        return None
    if not hmac.compare_digest(signature.encode(), _signature(reschedule_id, expires).encode()):
        return None
    return reschedule_id if expires > calendar.timegm(slots.now_utc().timetuple()) else None


def _when(value: datetime, service) -> str:
    tz = slots.tz_of(service)
    return f"{value.replace(tzinfo=timezone.utc).astimezone(tz).strftime('%a %d %b %Y, %H:%M')} ({getattr(tz, 'key', 'UTC')})"


def _dispatch(fn, *args) -> None:
    def runner():
        try:
            fn(*args)
        except Exception:
            logger.exception("reschedule proposal e-mail failed")

    threading.Thread(target=runner, name="reschedule-email", daemon=True).start()


def _send(recipient: str, subject: str, body: str) -> None:
    from app.services.notification_delivery_service import _send_email_notification

    if not (settings.email_user and settings.email_pass):
        logger.warning("reschedule proposal e-mail not sent: e-mail is not configured")
        return
    _send_email_notification(recipient, subject, body)


def send_proposal(booking: ServiceBooking, service, r: ServiceBookingReschedule, request_base: str | None = None) -> bool:
    """Call after the proposal is committed. False when this customer is not e-mailed, or no address for the links is configured."""
    if not wanted(booking):
        return False
    base = settings.PUBLIC_API_BASE_URL.strip() or ("" if settings.is_production else (request_base or ""))
    if not base:
        logger.warning("reschedule proposal e-mail not sent: set PUBLIC_API_BASE_URL so the links can be built")
        return False
    link = f"{base.rstrip('/')}{PATH}?token={make_token(r)}"
    name = service.service_name
    body = "\n".join([
        f"Hello {booking.customer_name or ''},".replace(" ,", ","), "",
        f"A new time is proposed for your appointment: {name}.", "",
        f"Current time:  {_when(r.old_starts_at, service)}",
        f"Proposed time: {_when(r.new_starts_at, service)}",
        *([f"Reason: {r.reason}"] if r.reason else []), "",
        f"Accept the new time:  {link}&choice=accept",
        f"Keep your current time (decline):  {link}&choice=decline", "",
        f"Please answer before {_when(r.hold_expires_at, service)}. Until you accept, your appointment stays at its current time.",
        "These links are for you only; do not forward this message.",
    ])
    _dispatch(_send, booking.customer_email, f"New time proposed: {name}", body)
    return True


def _page(title: str, inner: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{escape(title)}</title></head>"
            '<body style="font-family:system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem;line-height:1.5">'
            f"<h1 style=\"font-size:1.3rem\">{escape(title)}</h1>{inner}</body></html>")


def _closed(status: str | None) -> tuple[int, str]:
    if status == "accepted":
        return 200, _page("New time accepted", "<p>Your appointment has moved to the new time. An updated calendar invitation is on its way.</p>")
    if status == "declined":
        return 200, _page("Proposal declined", "<p>Your appointment stays at its original time.</p>")
    if status is not None:
        return 410, _page("This proposal is closed", "<p>It can no longer be answered. Your appointment stays as it is. Contact the business if you need a change.</p>")
    return 404, _page("Link not valid", "<p>This link is not valid or has expired. Your appointment stays as it is. Contact the business if you need a change.</p>")


def _load(db: Session, token: str) -> tuple[ServiceBookingReschedule | None, ServiceBooking | None]:
    reschedule_id = read_token(token)
    r = db.get(ServiceBookingReschedule, reschedule_id) if reschedule_id else None
    if r is None or r.kind != "admin_proposal":
        return None, None
    return r, db.get(ServiceBooking, r.booking_id)


def view_page(db: Session, token: str, choice: str) -> tuple[int, str]:
    """GET: shows the proposal and asks to confirm. Changes nothing."""
    r, booking = _load(db, token)
    if r is None:
        return _closed(None)
    if r.status != "pending":
        return _closed(r.status)
    service = booking.service
    buttons = [("accept", "Accept the new time"), ("decline", "Decline, keep my current time")]
    if choice == "decline":
        buttons.reverse()
    forms = "".join(
        f'<form method="post" action="respond" style="margin:.5rem 0"><input type="hidden" name="token" value="{escape(token)}">'
        f'<input type="hidden" name="choice" value="{value}"><button type="submit" style="padding:.6rem 1rem">{label}</button></form>'
        for value, label in buttons)
    return 200, _page("A new time for your appointment", (
        f"<p><strong>{escape(service.service_name)}</strong></p><p>Current time: {escape(_when(r.old_starts_at, service))}<br>"
        f"Proposed time: <strong>{escape(_when(r.new_starts_at, service))}</strong></p>"
        + (f"<p>Reason: {escape(r.reason)}</p>" if r.reason else "") + forms))


def answer(db: Session, token: str, choice: str) -> tuple[int, str]:
    """POST: accept or decline on behalf of the booking's customer."""
    from fastapi import HTTPException

    from app.services import service_booking_reschedule as reschedules

    r, booking = _load(db, token)
    if r is None or choice not in ("accept", "decline"):
        return _closed(None)
    if r.status != "pending":
        return _closed(r.status)
    try:
        r = reschedules.answer_by_link(db, r.id, choice)
    except HTTPException as exc:
        db.rollback()
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return exc.status_code, _page("The new time could not be confirmed",
                                      f"<p>{escape(str(detail.get('message') or 'Please contact the business.'))}</p><p>Your appointment keeps its current time.</p>")
    return _closed(r.status)
