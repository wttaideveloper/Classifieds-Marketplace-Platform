"""Automatic virtual meetings for Service bookings, on the same Meetings infrastructure as Events and Training sessions
(meeting_service: Zoom, Google Meet, Microsoft Teams; the business's OAuth connection; encrypted tokens; retries; failure alerts).

Settings, per Service (GET/PUT /meetings/services/{service_id}):
    provider / auto_generate      which connected provider creates the links, and whether it does so automatically
                                  (null = the business defaults in /meetings/settings)
    manual_link                   the Service's own pasted link (Service.meeting_url, with meeting_passcode / meeting_instructions). It is the
                                  FALLBACK: used for any booking that has no generated meeting (automatic links off, no provider connected, or the
                                  provider failed). Kept exactly as before; editing the Service still edits it.

One meeting per booking, or one shared meeting per slot when the Service takes more than one participant per slot (max_participants > 1):
    a booking becomes confirmed (free booking, verified payment, manual booking)  -> the meeting is created, when automatic links are on
    the booking is rescheduled                                                     -> the meeting is moved (its link is kept); a shared slot meeting
                                                                                      is created for the new slot and the old one removed when empty
    the booking is cancelled                                                       -> its own meeting is deleted at the provider; a shared slot meeting
                                                                                      is deleted only when nobody else is left in the slot
A provider failure never touches the booking: the meeting is `failed` with the reason, retried in the background, the Enterprise Admin is alerted
(meeting_link_failed) and the Service's pasted link (if any) is used meanwhile. Every hook here runs after the booking change is committed and
never raises.
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.orm import Session

from app.services import meeting_capacity
from app.services import meeting_service as ms

logger = logging.getLogger(__name__)

KIND_SERVICE, KIND_BOOKING, KIND_SLOT = "service", "service_booking", "service_slot"
VIRTUAL = ("virtual", "hybrid")
ACTIVE = ("confirmed", "in_progress", "cancellation_requested")


def _virtual_service(service) -> bool:
    modes = [str(m).lower() for m in (getattr(service, "delivery_modes", None) or [])]
    return any(m in VIRTUAL for m in modes) or bool(getattr(service, "meeting_url", None))


def _shared(service) -> bool:
    try:
        return int(service.max_participants or 1) > 1
    except (TypeError, ValueError):
        return False


def _places(service) -> int:
    """Seats of one time slot: every booking that shares the slot's meeting fits inside this."""
    return meeting_capacity.positive(service.max_participants) or 1


def _tenant(db: Session, service):
    from app.services.service_booking_service import _service_tenant

    return _service_tenant(db, service)


def _slot_scope(starts_at: datetime) -> str:
    return starts_at.replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- targets

def service_target(db: Session, service) -> ms.Target:
    """The Service itself: holds the settings and the pasted (fallback) link. It never has a generated meeting of its own."""
    def store(link, provider):
        service.meeting_url = link
        if provider:
            service.meeting_provider = provider

    return ms.Target(kind=KIND_SERVICE, owner=service, resource_id=service.id, scope="", tenant_id=_tenant(db, service), title=service.service_name or "Service",
                     description=None, start=lambda: None, end=lambda: None, virtual=_virtual_service(service), eligible=False,
                     stored_link=lambda: ms._real_link(service.meeting_url), store=store, notify_target={}, label="service",
                     not_virtual_message="An in-person service has no meeting", audience=lambda: _places(service))


def booking_target(db: Session, booking) -> ms.Target:
    service = booking.service
    shared = _shared(service)
    title = f"{service.service_name or 'Appointment'}" + ("" if shared else f" ({booking.reference or str(booking.id)[:8]})")
    return ms.Target(kind=KIND_SLOT if shared else KIND_BOOKING, owner=booking, resource_id=service.id if shared else booking.id,
                     scope=_slot_scope(booking.starts_at) if shared else "", tenant_id=booking.tenant_id or _tenant(db, service), title=title,
                     description=None, start=lambda: booking.starts_at, end=lambda: booking.ends_at, virtual=booking.delivery_mode in VIRTUAL,
                     eligible=booking.status in ACTIVE, stored_link=lambda: None, store=lambda link, provider: None, notify_target={}, label="appointment",
                     not_virtual_message="An in-person appointment has no meeting", audience=lambda: _places(service))


def _settings_row(db: Session, service):
    return ms._row(db, service_target(db, service), create=False)


def _choice(db: Session, service) -> tuple[str | None, bool]:
    """(provider, automatic) for the Service: its own choice, else the business defaults."""
    row = _settings_row(db, service)
    tenant = _tenant(db, service)
    prefs = ms.merchant_settings(db, tenant) if tenant else None
    provider = (row.provider if row else None) or (prefs.default_provider if prefs else None)
    return provider, ms._auto(row, prefs)


# ---------------------------------------------------------------- the link a booking uses

def resolve(db: Session, booking) -> dict:
    """What a booking's meeting is now: the generated meeting, else the Service's pasted link (fallback), else nothing."""
    service = booking.service
    row = ms._row(db, booking_target(db, booking), create=False) if booking.delivery_mode in VIRTUAL else None
    provider, auto = _choice(db, service)
    if row is not None and row.status == "created" and row.join_url:
        return {"source": "generated", "url": row.join_url, "passcode": row.passcode, "dial_in": row.dial_in, "provider": row.provider,
                "instructions": service.meeting_instructions, "status": "created", "last_error": None, "attempts": 0, "generated_at": ms._aware(row.generated_at)}
    fallback = ms._real_link(service.meeting_url)
    failed = row is not None and row.status == "failed"
    base = {"status": "failed" if failed else ("manual" if fallback else "none"), "last_error": row.last_error if failed else None,
            "attempts": row.attempts if row else 0, "generated_at": None}
    if fallback:
        return {"source": "manual", "url": fallback, "passcode": service.meeting_passcode, "dial_in": None, "provider": service.meeting_provider,
                "instructions": service.meeting_instructions, **base}
    return {"source": "none", "url": None, "passcode": None, "dial_in": None, "provider": row.provider if row else provider, "instructions": service.meeting_instructions,
            **base}


def staff_state(db: Session, booking) -> dict:
    """For the Enterprise Admin, the assigned Provider and the Super Admin: the actual link, provider, passcode, status and failure."""
    service = booking.service
    if booking.delivery_mode not in VIRTUAL:
        return {"booking_id": str(booking.id), "virtual": False, "status": "not_applicable", "link_source": "none", "meeting_link": None, "provider": None,
                "provider_label": None, "passcode": None, "dial_in": None, "instructions": None, "auto_generate": False, "shared_with_slot": False,
                "connection_status": None, "last_error": None, "attempts": 0, "needs_attention": False, "generated_at": None, "manual_fallback": None,
                "capacity": None, "in_progress": False}
    state = resolve(db, booking)
    provider, auto = _choice(db, service)
    tenant = _tenant(db, service)
    conn = ms._connection(db, tenant, provider) if provider and tenant else None
    places = _places(service)
    capacity = (meeting_capacity.verdict(places, getattr(conn, "capabilities", None)) if conn is not None and conn.status == "connected"
                else meeting_capacity.not_checked(places))
    return {"capacity": capacity, "in_progress": ms._being_created(ms._row(db, booking_target(db, booking), create=False)),
            "booking_id": str(booking.id), "virtual": True, "status": state["status"], "link_source": state["source"], "meeting_link": state["url"],
            "provider": state["provider"], "provider_label": ms.LABELS.get(state["provider"]) or state["provider"], "passcode": state["passcode"],
            "dial_in": state["dial_in"], "instructions": state["instructions"], "auto_generate": auto, "shared_with_slot": _shared(service),
            "connection_status": "not_connected" if provider and conn is None else (conn.status if conn else None), "last_error": state["last_error"],
            "attempts": state["attempts"], "needs_attention": state["status"] == "failed",
            "generated_at": state["generated_at"], "manual_fallback": ms._real_link(service.meeting_url)}


# ---------------------------------------------------------------- creating, moving and removing

def ensure(db: Session, booking, actor: dict | None = None, *, force: bool = False) -> dict | None:
    """Create the booking's meeting (or join its slot's shared meeting) when automatic links are on. force=True is Generate / Retry."""
    if booking.delivery_mode not in VIRTUAL or booking.status not in ACTIVE:
        return None
    service = booking.service
    provider, auto = _choice(db, service)
    if not force and (not auto or not provider):
        return None
    t = booking_target(db, booking)
    row = ms._row(db, t)
    if not row.provider and provider:
        row.provider = provider
    if row.auto_generate is None:
        row.auto_generate = auto
    db.flush()
    return ms.generate(db, t, actor, force=force)


def _remove_for(db: Session, booking, starts_at: datetime | None = None, reason: str = "cancelled") -> None:
    from app.models.meeting_model import MeetingLink

    service = booking.service
    if _shared(service):
        when = starts_at or booking.starts_at
        if _others_in_slot_at(db, booking, when):
            return                                                         # others are still using the shared meeting
        row = db.query(MeetingLink).filter(MeetingLink.resource_type == KIND_SLOT, MeetingLink.resource_id == service.id,
                                           MeetingLink.scope == _slot_scope(when)).first()
    else:
        row = db.query(MeetingLink).filter(MeetingLink.resource_type == KIND_BOOKING, MeetingLink.resource_id == booking.id).first()
    if row is not None and row.external_id:
        ms.remove_generated_row(db, row, reason=reason)


def _others_in_slot_at(db: Session, booking, when: datetime) -> int:
    from app.models.service_booking_model import ServiceBooking

    return db.query(ServiceBooking).filter(ServiceBooking.service_id == booking.service_id, ServiceBooking.starts_at == when, ServiceBooking.id != booking.id,
                                           ServiceBooking.status.in_(ACTIVE)).count()


def _safely(db: Session, what: str, fn) -> None:
    try:
        fn()
    except Exception:
        logger.exception("service meeting sync failed: %s", what)
        try:
            db.rollback()
        except Exception:
            pass


def on_confirmed(db: Session, booking) -> None:
    _safely(db, f"booking {booking.id} confirmed", lambda: ensure(db, booking))


def on_cancelled(db: Session, booking) -> None:
    _safely(db, f"booking {booking.id} cancelled", lambda: _remove_for(db, booking))


def on_rescheduled(db: Session, booking, old_starts_at: datetime) -> None:
    def run():
        if booking.delivery_mode not in VIRTUAL:
            return
        if _shared(booking.service):
            _remove_for(db, booking, old_starts_at, reason="rescheduled")   # leaves the old slot's meeting to anyone still in it
            ensure(db, booking)                                             # joins (or creates) the new slot's meeting
        else:
            row = ms._row(db, booking_target(db, booking), create=False)
            if row is not None and row.status == "created":
                ms.push_schedule(db, booking_target(db, booking))           # same link, new time at the provider
            else:
                ensure(db, booking)
    _safely(db, f"booking {booking.id} rescheduled", run)


def target_for_row(db: Session, row) -> ms.Target | None:
    """The background retry: the booking (or a still-active booking of the slot) a failed row belongs to."""
    from app.models.service_booking_model import ServiceBooking

    if row.resource_type == KIND_BOOKING:
        booking = db.get(ServiceBooking, row.resource_id)
        return booking_target(db, booking) if booking is not None and booking.status in ACTIVE else None
    if row.resource_type == KIND_SLOT:
        try:
            when = datetime.fromisoformat(row.scope)
        except ValueError:
            return None
        booking = db.query(ServiceBooking).filter(ServiceBooking.service_id == row.resource_id, ServiceBooking.starts_at == when,
                                                  ServiceBooking.status.in_(ACTIVE)).first()
        return booking_target(db, booking) if booking is not None else None
    return None
