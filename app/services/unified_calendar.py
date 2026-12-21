"""One calendar for the Enterprise Admin, the Provider and the Super Admin: Service appointments, Event sessions and Training live sessions.

    GET /api/v1/calendar?date_from=&date_to=&timezone=&modules=service,event,training&...

Who sees what (decided by the caller's role, never by a parameter):
    Enterprise Admin   everything of their business (enterprise_id narrows to one enterprise of it)
    Provider           only what is assigned to them: their Service appointments (ServiceBooking.provider_user_id), the live sessions of
                       Trainings they instruct (Training.instructor_id), and the Event sessions they are the linked speaker of
                       (sessions[].speaker_user_id), each with its parent Event. A speaker who is only a typed name sees nothing
    Super Admin        every business (read only); tenant_id / enterprise_id narrow it
    Customer           403 (their calendar is My Bookings)

Entries:
    service_appointment     one per booking of a one-to-one Service, with the customer name and booking reference
    service_group_slot      one per slot of a Service that takes several participants: attendee count and the bookings in it
    event                   an Event without sessions: one entry for its whole duration
    event_session           one per session of an Event
    training                a published Training's overall scheduled period (start_date to end_date, possibly many days), whatever its enrolment, with the
                            enrolment counts. Shown whether or not it has live sessions
    training_session        one per live session of a Training, shown in addition to the Training's own entry
Group entries carry `attendees` {registered, capacity, available, pending_payment} instead of a line per participant. Times are ISO-8601 in the
requested `timezone`; `source_timezone` is the listing's own. No meeting link is in the feed (`meeting.link_ready` says whether there is one);
the link comes from the entry's detail. The range is at most MAX_DAYS local days and MAX_ENTRIES entries (422 otherwise, never cut short).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from datetime import time as clock_time
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

MAX_DAYS = 62
MAX_ENTRIES = 3000
MODULES = ("service", "event", "training")
LEGEND = {
    "pending_payment": "Awaiting payment (seat or slot held)", "confirmed": "Confirmed", "in_progress": "In progress", "change_requested": "Cancellation or reschedule requested",
    "completed": "Completed", "no_show": "No-show", "cancelled": "Cancelled", "scheduled": "Scheduled session", "full": "Scheduled session, fully booked",
}
EVENT_STATUSES = ("published", "completed")
TRAINING_STATUSES = ("published", "completed")
TRAINING_ENROLLED = ("enrolled", "active", "completed", "approved", "attended")
SERVICE_HIDDEN = ("cancelled", "expired")


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _int(value) -> int | None:
    try:
        return int(float(str(value).strip())) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _local(dt: datetime, tz: ZoneInfo) -> str:
    return dt.replace(tzinfo=timezone.utc).astimezone(tz).isoformat()


def _as_uuid(value) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


def _attendees(registered: int, capacity: int | None, pending: int = 0) -> dict:
    return {"registered": registered, "capacity": capacity, "pending_payment": pending,
            "available": max(capacity - registered - pending, 0) if capacity is not None else None}


def _color(status: str, attendees: dict | None = None) -> str:
    if status in ("cancellation_requested",):
        return "change_requested"
    if status in LEGEND:
        if status == "scheduled" and attendees and attendees.get("capacity") is not None and attendees.get("available") == 0:
            return "full"
        return status
    return "scheduled"


# ---------------------------------------------------------------- scope

class Scope:
    def __init__(self, db: Session, actor, *, tenant_id: UUID | None, enterprise_id: UUID | None):
        from app.models.enterprise_model import Enterprise

        if not actor.is_staff:
            raise _err(403, "STAFF_ONLY", "The calendar is for the business, its Providers and the platform. Customers use My Bookings")
        self.actor, self.provider = actor, actor.role == "provider"
        tenant = actor.tenant_id if actor.role in ("admin", "provider") else tenant_id
        self.enterprise_ids: list[UUID] | None = None
        if enterprise_id is not None:
            enterprise = db.get(Enterprise, enterprise_id)
            if enterprise is None or (tenant is not None and enterprise.tenant_id != tenant):
                raise _err(404, "ENTERPRISE_NOT_FOUND", "Enterprise not found")
            self.enterprise_ids, tenant = [enterprise.id], enterprise.tenant_id
        elif tenant is not None:
            self.enterprise_ids = [e for (e,) in db.query(Enterprise.id).filter(Enterprise.tenant_id == tenant).all()]
        self.tenant, self.narrowed = tenant, enterprise_id

    def owned(self, model):
        """Rows of a listing (Event, Training) that belong to the scope: by tenant, or by one of its enterprises."""
        if self.tenant is None and self.enterprise_ids is None:
            return None
        clauses = []
        if self.tenant is not None and self.enterprise_ids is None:
            clauses.append(model.tenant_id == self.tenant)
        if self.enterprise_ids is not None:
            clauses.append(model.enterprise_id.in_(self.enterprise_ids or [UUID(int=0)]))
        return or_(*clauses)


# ---------------------------------------------------------------- feed

def feed(db: Session, actor, *, date_from: date, date_to: date, tz_name: str | None, modules: list[str] | None = None, tenant_id: UUID | None = None,
         enterprise_id: UUID | None = None, provider_id: UUID | None = None, service_id: UUID | None = None, event_id: UUID | None = None,
         training_id: UUID | None = None, include_cancelled: bool = False) -> dict:
    try:
        tz = ZoneInfo(tz_name or "Asia/Kolkata")
    except Exception:
        raise _err(422, "INVALID_TIMEZONE", "timezone must be an IANA name such as Asia/Kolkata")
    if date_to < date_from:
        raise _err(422, "INVALID_RANGE", "date_to is before date_from")
    if (date_to - date_from).days + 1 > MAX_DAYS:
        raise _err(422, "RANGE_TOO_LONG", f"A calendar range is at most {MAX_DAYS} days", max_days=MAX_DAYS)
    wanted = [m for m in (modules or MODULES) if m in MODULES]
    if not wanted:
        raise _err(422, "INVALID_MODULES", f"modules is a comma separated list of: {', '.join(MODULES)}")
    scope = Scope(db, actor, tenant_id=tenant_id, enterprise_id=enterprise_id)
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    items: list[dict] = []
    if "service" in wanted and event_id is None and training_id is None:
        items += _services(db, scope, start, end, tz, provider_id=provider_id, service_id=service_id, include_cancelled=include_cancelled)
    # whose speaker assignments to show: the Provider's own, or the Provider the business filtered by. None = everything of the business
    speaker = scope.actor.id if scope.provider else provider_id
    if "event" in wanted and service_id is None and training_id is None and not (scope.provider and provider_id not in (None, scope.actor.id)):
        items += _events(db, scope, start, end, tz, event_id=event_id, include_cancelled=include_cancelled, speaker=speaker)
    if "training" in wanted and service_id is None and event_id is None:
        items += _training_ranges(db, scope, start, end, tz, training_id=training_id, provider_id=provider_id, include_cancelled=include_cancelled)
        items += _trainings(db, scope, start, end, tz, training_id=training_id, provider_id=provider_id, include_cancelled=include_cancelled)
    if len(items) > MAX_ENTRIES:
        raise _err(422, "TOO_MANY_ENTRIES", f"{len(items)} entries in this range: choose a shorter range or a filter", total=len(items), max_entries=MAX_ENTRIES)
    items.sort(key=lambda i: (i["_start"], i["id"]))
    for item in items:
        item.pop("_start")
    return {"items": items, "total": len(items), "date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "timezone": str(tz),
            "range_starts_at": _local(start, tz), "range_ends_at": _local(end, tz), "modules": wanted,
            "scope": "assigned" if scope.provider else ("platform" if actor.role == "super_admin" and scope.tenant is None else "business"),
            "legend": [{"key": k, "label": v} for k, v in LEGEND.items()]}


# ---------------------------------------------------------------- services

def _services(db: Session, scope: Scope, start: datetime, end: datetime, tz: ZoneInfo, *, provider_id, service_id, include_cancelled) -> list[dict]:
    from app.models.service_booking_model import ServiceBooking
    from app.models.service_model import Service
    from app.services import service_booking_service as sb
    from app.services import service_meetings

    sb.expire_stale_holds(db)
    query = db.query(ServiceBooking).join(Service, Service.id == ServiceBooking.service_id).filter(ServiceBooking.starts_at < end, ServiceBooking.ends_at > start)
    if scope.provider:
        query = query.filter(ServiceBooking.provider_user_id == scope.actor.id, ServiceBooking.tenant_id == scope.actor.tenant_id)
    elif scope.enterprise_ids is not None:
        query = query.filter(ServiceBooking.enterprise_id.in_(scope.enterprise_ids or [UUID(int=0)]))
    if provider_id is not None:
        query = query.filter(ServiceBooking.provider_user_id == provider_id)
    if service_id is not None:
        query = query.filter(ServiceBooking.service_id == service_id)
    if not include_cancelled:
        query = query.filter(ServiceBooking.status.notin_(SERVICE_HIDDEN))
    rows = query.order_by(ServiceBooking.starts_at, ServiceBooking.id).all()
    out, groups = [], {}
    for b in rows:
        service = b.service
        online = b.delivery_mode in service_meetings.VIRTUAL
        if service_meetings._shared(service):
            key = (b.service_id, b.starts_at)
            groups.setdefault(key, []).append(b)
            continue
        link = service_meetings.resolve(db, b) if online else None
        status = sb.stage_of(b) if b.status == "pending" else b.status
        out.append({
            "_start": b.starts_at, "id": f"service_booking:{b.id}", "module": "service", "kind": "service_appointment", "title": service.service_name,
            "subtitle": b.customer_name, "starts_at": _local(b.starts_at, tz), "ends_at": _local(b.ends_at, tz), "timezone": str(tz), "source_timezone": b.time_zone,
            "status": status, "color_key": _color("pending_payment" if status == "pending_payment" else b.status), "delivery_mode": b.delivery_mode,
            "enterprise_id": b.enterprise_id, "provider_id": b.provider_user_id, "provider_name": b.provider_name,
            "attendees": _attendees(int(b.participants or 1) if b.status not in SERVICE_HIDDEN else 0, 1),
            "meeting": {"online": online, "link_ready": bool(link and link["url"]), "link_source": link["source"] if link else None} if online else None,
            "service_id": b.service_id, "booking_ids": [b.id], "reference": b.reference, "customer_name": b.customer_name, "payment_status": b.payment_status,
            "event_id": None, "session_id": None, "training_id": None, "detail_path": f"/api/v1/service-bookings/{b.id}",
        })
    for (sid, starts), bookings in groups.items():
        service, first = bookings[0].service, bookings[0]
        active = [b for b in bookings if b.status not in SERVICE_HIDDEN]
        pending = sum(int(b.participants or 1) for b in active if b.status == "pending")
        registered = sum(int(b.participants or 1) for b in active if b.status != "pending")
        online = any(b.delivery_mode in service_meetings.VIRTUAL for b in active)
        link = service_meetings.resolve(db, next(b for b in active if b.delivery_mode in service_meetings.VIRTUAL)) if online else None
        attendees = _attendees(registered, _int(service.max_participants), pending)
        status = "scheduled" if active else "cancelled"
        out.append({
            "_start": starts, "id": f"service_slot:{sid}:{starts.replace(microsecond=0).isoformat()}", "module": "service", "kind": "service_group_slot",
            "title": service.service_name, "subtitle": f"{registered} booked", "starts_at": _local(starts, tz), "ends_at": _local(first.ends_at, tz), "timezone": str(tz),
            "source_timezone": first.time_zone, "status": status, "color_key": _color(status, attendees), "delivery_mode": first.delivery_mode,
            "enterprise_id": first.enterprise_id, "provider_id": first.provider_user_id, "provider_name": first.provider_name, "attendees": attendees,
            "meeting": {"online": True, "link_ready": bool(link and link["url"]), "link_source": link["source"] if link else None} if online else None,
            "service_id": sid, "booking_ids": [b.id for b in bookings], "reference": None, "customer_name": None, "payment_status": None,
            "event_id": None, "session_id": None, "training_id": None, "detail_path": f"/api/v1/services/{sid}/bookings",
        })
    return out


# ---------------------------------------------------------------- events

def _events(db: Session, scope: Scope, start: datetime, end: datetime, tz: ZoneInfo, *, event_id, include_cancelled, speaker: UUID | None = None) -> list[dict]:
    """Sessions (or the whole Event when it has none). With `speaker`: only Events that person is a linked speaker in, as their
    own sessions plus one `event` entry for the parent's whole period."""
    from sqlalchemy import func

    from app.models.event_aux_models import EventOrder, EventRegistration
    from app.models.event_model import Event
    from app.repository.event_repo import event_tenant_clause
    from app.services import meeting_service as ms

    statuses = EVENT_STATUSES + (("cancelled",) if include_cancelled else ())
    pad = timedelta(days=2)                                                     # event times are local wall-clock: filter loosely, then exactly
    query = db.query(Event).filter(Event.is_deleted.is_(False), Event.status.in_(statuses), Event.start_date.isnot(None), Event.start_date < end + pad,
                                   func.coalesce(Event.end_date, Event.start_date) > start - pad)     # sessions fall within the event's dates
    if scope.provider:      # by the owning business, which an Event keeps even without an enterprise
        query = query.filter(event_tenant_clause(scope.actor.tenant_id))
        if scope.narrowed is not None:
            query = query.filter(Event.enterprise_id == scope.narrowed)
    else:
        owned = scope.owned(Event)
        if owned is not None:
            query = query.filter(owned)
    if event_id is not None:
        query = query.filter(Event.id == event_id)
    out = []
    for event in query.all():
        sessions = [s for s in (event.sessions or []) if isinstance(s, dict) and s.get("id")]
        shown = sessions if speaker is None else [s for s in sessions if str(s.get("speaker_user_id")) == str(speaker)]
        if speaker is not None and not shown:
            continue
        regs = db.query(EventRegistration.session_id).filter(EventRegistration.event_id == event.id, EventRegistration.status.in_(("confirmed", "attended"))).all()
        pending = db.query(func.count(EventOrder.id)).filter(EventOrder.event_id == event.id, EventOrder.payment_status == "pending",
                                                             EventOrder.status.notin_(("cancelled", "refunded"))).scalar() or 0
        capacity = _int(event.capacity)
        online = event.delivery_mode in ms.VIRTUAL_MODES
        base = {"module": "event", "enterprise_id": event.enterprise_id, "provider_id": None, "provider_name": event.organiser_name, "delivery_mode": event.delivery_mode,
                "source_timezone": event.time_zone, "timezone": str(tz), "service_id": None, "booking_ids": [], "reference": None, "customer_name": None,
                "payment_status": None, "event_id": event.id, "training_id": None}
        if sessions:
            for session in shown:
                begins, ends = ms._session_clock(event, session, "start"), ms._session_clock(event, session, "end")
                if begins is None:
                    continue
                ends = ends or begins + timedelta(hours=1)
                if not (begins < end and ends > start):
                    continue
                sid = str(session["id"])
                registered = sum(1 for (reg_session,) in regs if reg_session in (None, "", sid))
                attendees = _attendees(registered, _int(session.get("capacity")) or capacity, pending)
                status = "cancelled" if event.status == "cancelled" else ("completed" if event.status == "completed" else "scheduled")
                link = ms._customer_item(db, ms.event_session_target(event, sid)) if online else None
                assigned = _as_uuid(session.get("speaker_user_id"))
                who = {"provider_id": assigned, "provider_name": session.get("speaker") or None} if assigned else {}
                out.append({**base, **who, "_start": begins, "id": f"event_session:{event.id}:{sid}", "kind": "event_session", "title": session.get("title") or event.title,
                            "subtitle": event.title, "starts_at": _local(begins, tz), "ends_at": _local(ends, tz), "status": status,
                            "color_key": _color(status, attendees), "attendees": attendees, "session_id": sid,
                            "meeting": {"online": True, "link_ready": bool(link and link["link_ready"]), "link_source": None} if online else None,
                            "detail_path": f"/api/v1/events/{event.id}"})
            if speaker is None:
                continue
        begins, ends = ms._utc(event.start_date, event), ms._utc(event.end_date, event) if event.end_date else None
        ends = ends or begins + timedelta(hours=1)
        if not (begins < end and ends > start):
            continue
        attendees = _attendees(len(regs), capacity, pending)
        status = "cancelled" if event.status == "cancelled" else ("completed" if event.status == "completed" else "scheduled")
        link = ms._customer_item(db, ms.event_target(event)) if online else None
        out.append({**base, "_start": begins, "id": f"event:{event.id}", "kind": "event", "title": event.title, "subtitle": None, "starts_at": _local(begins, tz),
                    "ends_at": _local(ends, tz), "status": status, "color_key": _color(status, attendees), "attendees": attendees, "session_id": None,
                    "meeting": {"online": True, "link_ready": bool(link and link["link_ready"]), "link_source": None} if online else None,
                    "detail_path": f"/api/v1/events/{event.id}"})
    return out


# ---------------------------------------------------------------- trainings

def _trainings(db: Session, scope: Scope, start: datetime, end: datetime, tz: ZoneInfo, *, training_id, provider_id, include_cancelled) -> list[dict]:
    from sqlalchemy import func

    from app.models.training_model import Training, TrainingEnrolment, TrainingLiveSession
    from app.services import meeting_service as ms

    statuses = TRAINING_STATUSES + (("cancelled",) if include_cancelled else ())
    pad = timedelta(days=2)
    query = (db.query(TrainingLiveSession, Training).join(Training, Training.id == TrainingLiveSession.training_id)
             .filter(Training.is_deleted.is_(False), Training.status.in_(statuses), TrainingLiveSession.scheduled_at < end + pad,
                     TrainingLiveSession.scheduled_at > start - pad - timedelta(days=1)))
    owned = scope.owned(Training)
    if owned is not None:
        query = query.filter(owned)
    if scope.provider:
        query = query.filter(Training.instructor_id == scope.actor.id)
    if provider_id is not None:
        query = query.filter(Training.instructor_id == provider_id)
    if training_id is not None:
        query = query.filter(Training.id == training_id)

    # (training, id, title, start, end, instructor id, instructor name, status, meeting target)
    sessions = []
    for live, training in query.all():
        begins = ms._utc(live.scheduled_at, training)
        sessions.append((training, live.id, live.title, begins, begins + timedelta(minutes=_int(live.duration_minutes) or 60), training.instructor_id,
                         training.instructor_name, (live.status or "scheduled").lower(), ms.training_session_target(training, live)))
    sessions += _lesson_sessions(db, scope, statuses, training_id=training_id, provider_id=provider_id)
    counts: dict = {}
    out = []
    for training, session_id, title, begins, ends, instructor_id, instructor_name, session_status, target in sessions:
        if not (begins < end and ends > start):
            continue
        if training.id not in counts:
            enrolled = db.query(func.count(TrainingEnrolment.id)).filter(TrainingEnrolment.training_id == training.id,
                                                                         TrainingEnrolment.status.in_(TRAINING_ENROLLED)).scalar() or 0
            holding = db.query(func.count(TrainingEnrolment.id)).filter(TrainingEnrolment.training_id == training.id,
                                                                        TrainingEnrolment.status == "pending_payment").scalar() or 0
            counts[training.id] = (enrolled, holding)
        enrolled, holding = counts[training.id]
        attendees = _attendees(enrolled, _int(training.capacity), holding)
        status = "cancelled" if training.status == "cancelled" or session_status == "cancelled" else (
            "completed" if session_status in ("completed", "ended") or training.status == "completed" else "scheduled")
        link = ms._customer_item(db, target) if target is not None else {"link_ready": False}
        key = f"{training.id}:{session_id}" if target is None or target.kind == "training_lesson" else str(session_id)
        out.append({"_start": begins, "id": f"training_session:{key}", "module": "training", "kind": "training_session", "title": title or training.title,
                    "subtitle": training.title, "starts_at": _local(begins, tz), "ends_at": _local(ends, tz), "timezone": str(tz), "source_timezone": training.time_zone,
                    "status": status, "color_key": _color(status, attendees), "delivery_mode": training.delivery_mode, "enterprise_id": training.enterprise_id,
                    "provider_id": instructor_id, "provider_name": instructor_name, "attendees": attendees,
                    "meeting": {"online": target is not None, "link_ready": bool(link["link_ready"]), "link_source": None}, "service_id": None, "booking_ids": [],
                    "reference": None, "customer_name": None, "payment_status": None, "event_id": None, "session_id": str(session_id), "training_id": training.id,
                    "detail_path": f"/api/v1/trainings/{training.id}"})
    return out


def _lesson_sessions(db: Session, scope: Scope, statuses, *, training_id, provider_id) -> list[tuple]:
    """The curriculum's scheduled Live and Venue lessons (a venue one has no meeting target). A Provider sees the ones they instruct (lesson, else section, else Training instructor)."""
    from app.models.training_model import Training
    from app.services import training_live_lessons

    query = db.query(Training).filter(Training.is_deleted.is_(False), Training.status.in_(statuses))
    owned = scope.owned(Training)
    if owned is not None:
        query = query.filter(owned)
    if training_id is not None:
        query = query.filter(Training.id == training_id)
    wanted = [str(x) for x in (scope.actor.id if scope.provider else None, provider_id) if x]
    out = []
    for training in query.all():
        dated = [(lesson, True) for lesson in training_live_lessons.lessons(training)]
        dated += [(lesson, False) for lesson in training_live_lessons.venue_lessons(training)]
        for lesson, live in dated:
            if any(str(lesson.instructor_id) != person for person in wanted):
                continue
            instructor = _as_uuid(lesson.instructor_id)
            out.append((training, lesson.id, lesson.title, lesson.start_utc, lesson.end_utc, instructor,
                        training.instructor_name if instructor == training.instructor_id else None, "scheduled",
                        training_live_lessons.target(db, training, lesson.id) if live else None))
    return out


def _clock(value) -> clock_time | None:
    """'09:00', '9:00', '09:00:00' or '9:30 PM' -> a time; None when it is not a time of day."""
    text = str(value or "").strip().upper()
    if not text:
        return None
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p", "%I %p"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def _training_bounds(training) -> tuple[datetime, datetime]:
    """The Training's period in its own time zone (naive): start_date at start_time .. end_date at end_time. A date saved without a time of day (midnight)
    takes the Training's daily start / end time; with no end time the last day counts in full."""
    first = training.start_date
    if first.time() == clock_time(0, 0) and _clock(training.start_time):
        first = datetime.combine(first.date(), _clock(training.start_time))
    last = training.end_date or training.start_date
    if last.time() == clock_time(0, 0):
        closing = _clock(training.end_time)
        last = datetime.combine(last.date(), closing) if closing else datetime.combine(last.date(), clock_time(23, 59))
    return first, last


def _training_ranges(db: Session, scope: Scope, start: datetime, end: datetime, tz: ZoneInfo, *, training_id, provider_id, include_cancelled) -> list[dict]:
    """A published Training occupies its scheduled period (start_date .. end_date): one entry per Training that overlaps the range, for any delivery mode
    and any enrolment. Its live sessions, if it has any, are separate `training_session` entries."""
    from sqlalchemy import func

    from app.models.training_model import Training, TrainingEnrolment
    from app.services import meeting_service as ms

    statuses = TRAINING_STATUSES + (("cancelled",) if include_cancelled else ())
    pad = timedelta(days=2)
    query = db.query(Training).filter(Training.is_deleted.is_(False), Training.status.in_(statuses), Training.start_date.isnot(None), Training.start_date < end + pad,
                                      func.coalesce(Training.end_date, Training.start_date) > start - pad)
    owned = scope.owned(Training)
    if owned is not None:
        query = query.filter(owned)
    if scope.provider:
        query = query.filter(Training.instructor_id == scope.actor.id)
    if provider_id is not None:
        query = query.filter(Training.instructor_id == provider_id)
    if training_id is not None:
        query = query.filter(Training.id == training_id)
    out = []
    for training in query.all():
        first, last = _training_bounds(training)
        begins = ms._utc(first, training)
        ends = ms._utc(last, training)
        if ends <= begins:
            ends = begins + timedelta(hours=1)
        if not (begins < end and ends > start):
            continue
        enrolled = db.query(func.count(TrainingEnrolment.id)).filter(TrainingEnrolment.training_id == training.id, TrainingEnrolment.status.in_(TRAINING_ENROLLED)).scalar() or 0
        holding = db.query(func.count(TrainingEnrolment.id)).filter(TrainingEnrolment.training_id == training.id, TrainingEnrolment.status == "pending_payment").scalar() or 0
        attendees = _attendees(enrolled, _int(training.capacity), holding)
        status = "cancelled" if training.status == "cancelled" else ("completed" if training.status == "completed" else "scheduled")
        out.append({"_start": begins, "id": f"training:{training.id}", "module": "training", "kind": "training", "title": training.title, "subtitle": training.instructor_name,
                    "starts_at": _local(begins, tz), "ends_at": _local(ends, tz), "timezone": str(tz), "source_timezone": training.time_zone, "status": status,
                    "color_key": _color(status, attendees), "delivery_mode": training.delivery_mode, "enterprise_id": training.enterprise_id,
                    "provider_id": training.instructor_id, "provider_name": training.instructor_name, "attendees": attendees, "meeting": None, "service_id": None,
                    "booking_ids": [], "reference": None, "customer_name": None, "payment_status": None, "event_id": None, "session_id": None,
                    "training_id": training.id, "detail_path": f"/api/v1/trainings/{training.id}"})
    return out
