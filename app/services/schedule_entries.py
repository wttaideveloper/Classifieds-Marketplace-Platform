"""What appears in calendars: the entries of a Service booking, an Event and a Training, with their attendees.

Used by the merchant calendar sync (calendar_sync: one entry per appointment / group slot / event session / training live session) and by the
customer invitations (calendar_invites: one invitation per customer per entry). An entry is `active` while it should be in a calendar; an
inactive one is removed (sync) or cancelled (invitations). A paid booking waiting for payment is not active: nothing is written for it.
No meeting link is ever put in a calendar entry (it opens in the app, for confirmed customers only).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.orm import Session

SERVICE_ACTIVE = ("confirmed", "in_progress", "cancellation_requested")
EVENT_ACTIVE = ("published",)
REGISTRATION_ACTIVE = ("confirmed", "attended")
TRAINING_ACTIVE = ("published",)
ENROLMENT_ACTIVE = ("enrolled", "active", "completed", "approved", "attended")


@dataclass
class Attendee:
    email: str
    name: str | None
    active: bool


@dataclass
class Entry:
    resource_type: str                 # service_booking | service_slot | event | event_session | training_session
    resource_id: UUID
    scope: str
    tenant_id: UUID | None
    title: str
    start_utc: datetime
    end_utc: datetime
    active: bool
    uid: str                           # iCalendar UID of the customers' invitations
    merchant_description: str = ""
    customer_description: str = ""
    location: str | None = None
    organizer_name: str | None = None
    attendees: list[Attendee] = field(default_factory=list)
    label: str = ""                    # what a failure message calls it ("SB-...", "Wellness Week: Opening Talk")

    @property
    def key(self) -> str:
        return f"{self.resource_type}:{self.resource_id}:{self.scope}"

    def fingerprint(self, audience: str = "merchant") -> str:
        text = "|".join([self.title, self.start_utc.isoformat(), self.end_utc.isoformat(), self.location or "",
                         self.merchant_description if audience == "merchant" else self.customer_description, str(self.active)])
        return hashlib.sha256(text.encode()).hexdigest()


def _address(location) -> str | None:
    if location is None:
        return None
    parts = [getattr(location, k, None) for k in ("location_name", "address_line_1", "address_line_2", "city", "state", "postal_code", "country")]
    return ", ".join(p for p in parts if p) or None


def _venue_text(venue) -> str | None:
    if isinstance(venue, dict):
        parts = [venue.get(k) for k in ("name", "address", "address_line_1", "city", "state", "country")]
        return ", ".join(str(p) for p in parts if p) or None
    return str(venue) if venue else None


def _join_note(online: bool) -> str:
    return "Online: open the booking in the Invigorate Health app to join; the link opens shortly before the start." if online else ""


# ---------------------------------------------------------------- services

def _service_tenant(db: Session, service) -> UUID | None:
    from app.services.service_booking_service import _service_tenant as tenant_of

    return tenant_of(db, service)


def booking_invite_entry(db: Session, booking) -> Entry:
    """The customer's own appointment (one invitation per booking, the same UID as GET /service-bookings/{id}/calendar.ics)."""
    service = booking.service
    online = booking.delivery_mode in ("virtual", "hybrid")
    place = None if booking.delivery_mode == "virtual" else _address(getattr(service, "location", None))
    enterprise = getattr(service, "enterprise", None)
    org = getattr(enterprise, "business_short_name", None) or getattr(enterprise, "business_legal_name", None)
    ref = booking.reference or str(booking.id)[:8]
    return Entry(
        resource_type="service_booking", resource_id=booking.id, scope="", tenant_id=booking.tenant_id or _service_tenant(db, service),
        title=f"{service.service_name}" + (f" with {org}" if org else ""), start_utc=booking.starts_at, end_utc=booking.ends_at,
        active=booking.status in SERVICE_ACTIVE, uid=f"service-booking-{booking.id}@invigorate", location=place, organizer_name=org,
        customer_description="\n".join(x for x in (f"Booking reference: {ref}", f"Provider: {booking.provider_name}" if booking.provider_name else "", _join_note(online)) if x),
        attendees=[Attendee(booking.customer_email, booking.customer_name, booking.status in SERVICE_ACTIVE)] if booking.customer_email else [],
        label=ref,
    )


def booking_sync_entry(db: Session, booking) -> Entry:
    """For the merchant's calendar: the appointment, or the whole slot for a Service that takes several participants."""
    from app.models.service_booking_model import ServiceBooking

    service = booking.service
    online = booking.delivery_mode in ("virtual", "hybrid")
    tenant = booking.tenant_id or _service_tenant(db, service)
    place = None if booking.delivery_mode == "virtual" else _address(getattr(service, "location", None))
    try:
        shared = int(service.max_participants or 1) > 1
    except (TypeError, ValueError):
        shared = False
    if not shared:
        ref = booking.reference or str(booking.id)[:8]
        return Entry(resource_type="service_booking", resource_id=booking.id, scope="", tenant_id=tenant, title=f"{service.service_name}: {booking.customer_name or 'Customer'}",
                     start_utc=booking.starts_at, end_utc=booking.ends_at, active=booking.status in SERVICE_ACTIVE, uid=f"service-booking-{booking.id}@invigorate",
                     location=place, label=ref,
                     merchant_description="\n".join(x for x in (f"Booking {ref}", f"Customer: {booking.customer_name}" if booking.customer_name else "",
                                                                    f"Provider: {booking.provider_name}" if booking.provider_name else "",
                                                                    f"Participants: {booking.participants or 1}", "Online appointment" if online else "") if x))
    same_slot = db.query(ServiceBooking).filter(ServiceBooking.service_id == booking.service_id, ServiceBooking.starts_at == booking.starts_at).all()
    active = [b for b in same_slot if b.status in SERVICE_ACTIVE]
    scope = booking.starts_at.replace(microsecond=0).isoformat()
    return Entry(resource_type="service_slot", resource_id=service.id, scope=scope, tenant_id=tenant, title=f"{service.service_name} ({sum(int(b.participants or 1) for b in active)} booked)",
                 start_utc=booking.starts_at, end_utc=booking.ends_at, active=bool(active), uid=f"service-slot-{service.id}-{scope}@invigorate", location=place,
                 label=f"{service.service_name} {scope}",
                 merchant_description="\n".join([f"Group session, {len(active)} booking(s)"] + [f"- {b.customer_name} ({b.reference})" for b in active[:50]]))


# ---------------------------------------------------------------- events

def event_entries(db: Session, event) -> list[Entry]:
    from app.models.event_aux_models import EventRegistration
    from app.services import event_holds
    from app.services import meeting_service as ms

    regs = db.query(EventRegistration).filter(EventRegistration.event_id == event.id).all()
    active_event = event.status in EVENT_ACTIVE and not getattr(event, "is_deleted", False)
    online = event.delivery_mode in ms.VIRTUAL_MODES
    place = None if event.delivery_mode == "online" else _venue_text(event.venue)
    tenant = ms.event_tenant(event)
    org = event.organiser_name

    def people(session_id: str | None) -> list[Attendee]:
        return [Attendee(r.participant_email, r.participant_name, r.status in REGISTRATION_ACTIVE) for r in regs
                if r.participant_email and r.status not in event_holds.UNPAID and (session_id is None or (r.session_id or "") in ("", session_id))]

    sessions = [s for s in (event.sessions or []) if isinstance(s, dict) and s.get("id")]
    out = []
    if sessions:
        for s in sessions:
            begins, ends = ms._session_clock(event, s, "start"), ms._session_clock(event, s, "end")
            if begins is None:
                continue
            sid = str(s["id"])
            title = f"{event.title}: {s.get('title') or 'Session'}"
            out.append(Entry(resource_type="event_session", resource_id=event.id, scope=sid, tenant_id=tenant, title=title, start_utc=begins, end_utc=ends or begins + timedelta(hours=1),
                             active=active_event, uid=f"event-{event.id}-{sid}@invigorate", location=place, organizer_name=org, label=title,
                             merchant_description=f"{sum(1 for r in regs if r.status in REGISTRATION_ACTIVE)} registered",
                             customer_description=_join_note(online), attendees=people(sid)))
        return out
    begins = ms._utc(event.start_date, event)
    if begins is None:
        return []
    ends = ms._utc(event.end_date, event) if event.end_date else None
    return [Entry(resource_type="event", resource_id=event.id, scope="", tenant_id=tenant, title=event.title or "Event", start_utc=begins, end_utc=ends or begins + timedelta(hours=1),
                  active=active_event, uid=f"event-{event.id}@invigorate", location=place, organizer_name=org, label=event.title or "Event",
                  merchant_description=f"{sum(1 for r in regs if r.status in REGISTRATION_ACTIVE)} registered", customer_description=_join_note(online),
                  attendees=people(None))]


# ---------------------------------------------------------------- trainings

def training_entries(db: Session, training) -> list[Entry]:
    """One entry per live session. A purely self-paced Training has none: no calendar, no invitation."""
    from app.models.training_model import TrainingEnrolment, TrainingLiveSession
    from app.services import meeting_service as ms

    lives = db.query(TrainingLiveSession).filter(TrainingLiveSession.training_id == training.id).all()
    if not lives:
        return []
    enrolments = db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == training.id).all()
    learners = [Attendee(e.participant_email, e.participant_name, e.status in ENROLMENT_ACTIVE and not (e.access_expires_at and e.access_expires_at < datetime.utcnow()))
                for e in enrolments if e.participant_email]
    active_training = training.status in TRAINING_ACTIVE and not getattr(training, "is_deleted", False)
    tenant = ms.training_tenant(training)
    out = []
    for live in lives:
        begins = ms._utc(live.scheduled_at, training)
        try:
            minutes = int(str(live.duration_minutes or "60"))
        except ValueError:
            minutes = 60
        title = f"{training.title}: {live.title}" if live.title and live.title != training.title else (training.title or "Training session")
        out.append(Entry(resource_type="training_session", resource_id=live.id, scope="", tenant_id=tenant, title=title, start_utc=begins, end_utc=begins + timedelta(minutes=minutes),
                         active=active_training and (live.status or "scheduled") not in ("cancelled",), uid=f"training-session-{live.id}@invigorate",
                         location=training.venue if training.delivery_mode in ("physical", "hybrid") else None, organizer_name=training.instructor_name, label=title,
                         merchant_description=f"{sum(1 for a in learners if a.active)} enrolled", customer_description=_join_note(True), attendees=learners))
    return out
