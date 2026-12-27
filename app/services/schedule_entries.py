"""What appears in calendars: the entries of a Service booking, an Event and a Training, with their attendees.

Used by the merchant calendar sync (calendar_sync: one entry per appointment / group slot / event session / training live session) and by the
customer invitations (calendar_invites: one invitation per customer per entry). An entry is `active` while it should be in a calendar; an
inactive one is removed (sync) or cancelled (invitations). A paid booking waiting for payment is not active: nothing is written for it.
The meeting link goes only into the business's own calendar (`merchant_description` / `merchant_location`). It is never in anything a customer gets
(`customer_description` / `location`): customers open it in the app, where access is checked.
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
    merchant_location: str | None = None   # the business's calendar only: the place, else the meeting link
    meeting_ref: tuple | None = None       # (resource_type, resource_id, scope) of this entry's own meeting_links row
    time_zone: str | None = None           # the listing's own zone, for times written out in e-mails

    @property
    def key(self) -> str:
        return f"{self.resource_type}:{self.resource_id}:{self.scope}"

    def fingerprint(self, audience: str = "merchant") -> str:
        if audience == "merchant":
            place, description = self.merchant_location or self.location, self.merchant_description
        else:                                   # a wording change alone must not send everyone a new invitation
            place, description = self.location, self.customer_description.replace("open the event in", "open the booking in").replace("open the course in", "open the booking in")
        text = "|".join([self.title, self.start_utc.isoformat(), self.end_utc.isoformat(), place or "", description, str(self.active)])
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


def _join_note(online: bool, thing: str = "booking") -> str:
    return f"Online: open the {thing} in the Invigorate Health app to join; the link opens shortly before the start." if online else ""


def _meeting_of(db: Session, target) -> tuple[str | None, str | None]:
    """(link, passcode) of one meeting target, as customers would get it."""
    from app.services import meeting_service as ms

    row = ms._row(db, target, create=False)
    link, source = ms.effective_link(row)
    if link is None:
        link, source = target.stored_link(), "manual"
    return link, (row.passcode if link and row is not None and source == "generated" else None)


def _meeting_lines(link: str | None, passcode: str | None, note: str = "") -> list[str]:
    if not link:
        return []
    return [f"Meeting link{note}: {link}"] + ([f"Passcode: {passcode}"] if passcode else [])


def _booking_meeting(db: Session, booking) -> tuple[str | None, str | None]:
    from app.services import service_meetings

    if booking.delivery_mode not in service_meetings.VIRTUAL:
        return None, None
    state = service_meetings.resolve(db, booking)
    return state["url"], state["passcode"]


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
        label=ref, time_zone=booking.time_zone,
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
        link, passcode = _booking_meeting(db, booking)
        return Entry(resource_type="service_booking", resource_id=booking.id, scope="", tenant_id=tenant, title=f"{service.service_name}: {booking.customer_name or 'Customer'}",
                     start_utc=booking.starts_at, end_utc=booking.ends_at, active=booking.status in SERVICE_ACTIVE, uid=f"service-booking-{booking.id}@invigorate",
                     location=place, label=ref, time_zone=booking.time_zone, merchant_location=place or link, meeting_ref=("service_booking", booking.id, ""),
                     merchant_description="\n".join(x for x in (f"Booking {ref}", f"Customer: {booking.customer_name}" if booking.customer_name else "",
                                                                    f"Provider: {booking.provider_name}" if booking.provider_name else "",
                                                                    f"Participants: {booking.participants or 1}", "Online appointment" if online else "",
                                                                    *_meeting_lines(link, passcode)) if x))
    same_slot = db.query(ServiceBooking).filter(ServiceBooking.service_id == booking.service_id, ServiceBooking.starts_at == booking.starts_at).all()
    active = [b for b in same_slot if b.status in SERVICE_ACTIVE]
    scope = booking.starts_at.replace(microsecond=0).isoformat()
    attending = next((b for b in active if b.delivery_mode in ("virtual", "hybrid")), None)
    link, passcode = _booking_meeting(db, attending) if attending is not None else (None, None)
    return Entry(resource_type="service_slot", resource_id=service.id, scope=scope, tenant_id=tenant, title=f"{service.service_name} ({sum(int(b.participants or 1) for b in active)} booked)",
                 start_utc=booking.starts_at, end_utc=booking.ends_at, active=bool(active), uid=f"service-slot-{service.id}-{scope}@invigorate", location=place,
                 label=f"{service.service_name} {scope}", time_zone=booking.time_zone, merchant_location=place or link, meeting_ref=("service_slot", service.id, scope),
                 merchant_description="\n".join([f"Group session, {len(active)} booking(s)"] + _meeting_lines(link, passcode)
                                                + [f"- {b.customer_name} ({b.reference})" for b in active[:50]]))


# ---------------------------------------------------------------- events

def event_entries(db: Session, event) -> list[Entry]:
    """One entry per scheduled session, or one for the whole Event when it has no sessions.

    When it has sessions and none is scheduled (no usable date and start time), the business's calendar gets the whole Event instead, if the Event's own
    dates are valid. That fallback is for the business only: it has no `uid` and no attendees, so no customer is invited from it."""
    from app.models.event_aux_models import EventRegistration
    from app.services import event_holds
    from app.services import meeting_service as ms

    regs = db.query(EventRegistration).filter(EventRegistration.event_id == event.id).all()
    active_event = event.status in EVENT_ACTIVE and not getattr(event, "is_deleted", False)
    online = event.delivery_mode in ms.VIRTUAL_MODES
    place = None if event.delivery_mode == "online" else _venue_text(event.venue)
    tenant = ms.event_tenant(event)
    org = event.organiser_name
    zone = getattr(event, "time_zone", None)
    registered = f"{sum(1 for r in regs if r.status in REGISTRATION_ACTIVE)} registered"
    whole = _meeting_of(db, ms.event_target(event)) if online else (None, None)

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
            own = _meeting_of(db, ms.event_session_target(event, sid)) if online else (None, None)
            link, passcode = own if own[0] else whole                   # a session without its own meeting is joined through the event's
            note = "" if own[0] else " (the event's meeting)"
            out.append(Entry(resource_type="event_session", resource_id=event.id, scope=sid, tenant_id=tenant, title=title, start_utc=begins, end_utc=ends or begins + timedelta(hours=1),
                             active=active_event, uid=f"event-{event.id}-{sid}@invigorate", location=place, organizer_name=org, label=title,
                             merchant_description="\n".join([registered] + _meeting_lines(link, passcode, note)), merchant_location=place or link, time_zone=zone,
                             meeting_ref=("event_session", event.id, sid), customer_description=_join_note(online, "event"), attendees=people(sid)))
        if out:
            return out
    fallback = bool(sessions)
    begins = ms._utc(event.start_date, event)
    if begins is None:
        return []
    ends = ms._utc(event.end_date, event) if event.end_date else None
    if fallback and ends is not None and ends <= begins:
        return []
    return [Entry(resource_type="event", resource_id=event.id, scope="", tenant_id=tenant, title=event.title or "Event", start_utc=begins, end_utc=ends or begins + timedelta(hours=1),
                  active=active_event, uid="" if fallback else f"event-{event.id}@invigorate", location=place, organizer_name=org, label=event.title or "Event",
                  merchant_description="\n".join([registered] + _meeting_lines(*whole)), merchant_location=place or whole[0], time_zone=zone,
                  meeting_ref=("event", event.id, ""), customer_description=_join_note(online, "event"),
                  attendees=[] if fallback else people(None))]


# ---------------------------------------------------------------- trainings

def training_entries(db: Session, training) -> list[Entry]:
    """One entry per scheduled session: the curriculum's Live and Venue lessons and the standalone live sessions. A purely self-paced Training has
    none, and there is no entry for the Training's whole period."""
    from app.models.training_model import TrainingEnrolment, TrainingLiveSession
    from app.services import meeting_service as ms
    from app.services import training_live_lessons

    lives = db.query(TrainingLiveSession).filter(TrainingLiveSession.training_id == training.id).all()
    lessons = training_live_lessons.lessons(training)
    enrolments = db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == training.id).all()
    learners = [Attendee(e.participant_email, e.participant_name, e.status in ENROLMENT_ACTIVE and not (e.access_expires_at and e.access_expires_at < datetime.utcnow()))
                for e in enrolments if e.participant_email]
    active_training = training.status in TRAINING_ACTIVE and not getattr(training, "is_deleted", False)
    tenant = ms.training_tenant(training)
    enrolled = f"{sum(1 for a in learners if a.active)} enrolled"
    venue = training.venue if training.delivery_mode in ("physical", "hybrid") else None

    def titled(name) -> str:
        return f"{training.title}: {name}" if name and name != training.title else (training.title or "Training session")

    def entry(kind, resource_id, scope, title, begins, ends, active, uid, target, place, meeting_ref) -> Entry:
        link, passcode = _meeting_of(db, target) if target is not None else (None, None)          # in person: no meeting
        return Entry(resource_type=kind, resource_id=resource_id, scope=scope, tenant_id=tenant, title=title, start_utc=begins, end_utc=ends, active=active, uid=uid,
                     location=place, organizer_name=training.instructor_name, label=title, time_zone=training.time_zone, meeting_ref=meeting_ref,
                     merchant_location=place or link, merchant_description="\n".join([enrolled] + _meeting_lines(link, passcode)),
                     customer_description=_join_note(target is not None, "course"), attendees=learners)

    out = []
    for live in lives:
        begins = ms._utc(live.scheduled_at, training)
        try:
            minutes = int(str(live.duration_minutes or "60"))
        except ValueError:
            minutes = 60
        out.append(entry("training_session", live.id, "", titled(live.title), begins, begins + timedelta(minutes=minutes),
                         active_training and (live.status or "scheduled") not in ("cancelled",), f"training-session-{live.id}@invigorate",
                         ms.training_session_target(training, live), venue, ("training_session", live.id, "")))
    listed = {(e.title, e.start_utc) for e in out}
    for lesson in lessons:
        title = titled(lesson.title)
        if (title, lesson.start_utc) in listed:                         # the same class entered both ways is one calendar entry
            continue
        out.append(entry("training_lesson", training.id, lesson.id, title, lesson.start_utc, lesson.end_utc, active_training,
                         f"training-lesson-{training.id}-{lesson.id}@invigorate", training_live_lessons.target(db, training, lesson.id), None,
                         ("training_lesson", training.id, lesson.id)))
    for lesson in training_live_lessons.venue_lessons(training):
        out.append(entry("training_lesson", training.id, lesson.id, titled(lesson.title), lesson.start_utc, lesson.end_utc, active_training,
                         f"training-lesson-{training.id}-{lesson.id}@invigorate", None, lesson.location, None))
    out += _removed_lessons(db, training, {e.scope for e in out if e.resource_type == "training_lesson"}, tenant, learners)
    return out


def _removed_lessons(db: Session, training, current: set, tenant, learners: list[Attendee]) -> list[Entry]:
    """Lessons that were written to a calendar or invited to and are no longer scheduled: their entries go, and learners get a cancellation."""
    from app.models.calendar_sync_model import CalendarInvite, CalendarSyncItem

    gone: dict = {}
    for row in db.query(CalendarInvite).filter(CalendarInvite.resource_type == "training_lesson", CalendarInvite.resource_id == training.id).all():
        if row.scope not in current:
            gone[row.scope] = (row.title, row.starts_at)
    for row in db.query(CalendarSyncItem).filter(CalendarSyncItem.resource_type == "training_lesson", CalendarSyncItem.resource_id == training.id,
                                                 CalendarSyncItem.status != "removed").all():
        if row.scope not in current:
            gone[row.scope] = (row.title, row.starts_at)
    out = []
    for scope, (title, starts_at) in gone.items():
        begins = starts_at or datetime.utcnow()
        out.append(Entry(resource_type="training_lesson", resource_id=training.id, scope=scope, tenant_id=tenant, title=title or training.title or "Live lesson",
                         start_utc=begins, end_utc=begins + timedelta(hours=1), active=False, uid=f"training-lesson-{training.id}-{scope}@invigorate",
                         label=title or "Live lesson", time_zone=training.time_zone, attendees=learners))
    return out
