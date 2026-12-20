"""Customer calendar invitations by e-mail: an iCalendar REQUEST when a booking / registration / enrolment is confirmed or its schedule changes,
and a CANCEL when it is cancelled. Sent over the platform SMTP settings (SMTP_HOST, SMTP_PORT, email_user, email_pass).

    REQUEST   the entry is active and the customer is confirmed, and the customer has not had this version yet (fingerprint): the first one
              has SEQUENCE 0, every change sends the next SEQUENCE with the same UID, so the customer's calendar updates the same entry
    CANCEL    the customer had a REQUEST and the booking / registration / enrolment, or the whole Event / Training, is cancelled
    nothing   payment pending, a past entry, a self-paced Training (no sessions), or the business switched invitations off

The customer's Accept / Decline in their own calendar never changes the booking (the platform does not read replies). No meeting link is put
in an invitation. A send that fails is kept (calendar_invites, status failed) and retried by the finance job up to CALENDAR_INVITE_MAX_ATTEMPTS.
Every function here runs after the change is committed and never raises.
"""
from __future__ import annotations

import logging
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.calendar_sync_model import CalendarInvite
from app.services.schedule_entries import Entry

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.utcnow()


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _escape(text: str | None) -> str:
    return (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: lines longer than 75 octets continue on the next line after a space."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, current = [], b""
    for ch in line:
        piece = ch.encode("utf-8")
        if len(current) + len(piece) > (75 if not parts else 74):
            parts.append(current.decode("utf-8"))
            current = b""
        current += piece
    parts.append(current.decode("utf-8"))
    return "\r\n ".join(parts)


def organizer_address() -> str:
    return (settings.CALENDAR_INVITE_FROM or settings.email_user or "").strip()


def build_ics(entry: Entry, attendee_email: str, attendee_name: str | None, method: str, sequence: int) -> str:
    organizer = organizer_address()
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Invigorate Health//Bookings//EN", "CALSCALE:GREGORIAN", f"METHOD:{method}", "BEGIN:VEVENT",
        f"UID:{entry.uid}", f"SEQUENCE:{sequence}", f"DTSTAMP:{_fmt(_now())}", f"DTSTART:{_fmt(entry.start_utc)}", f"DTEND:{_fmt(entry.end_utc)}",
        f"SUMMARY:{_escape(entry.title)}",
    ]
    if entry.customer_description:
        lines.append(f"DESCRIPTION:{_escape(entry.customer_description)}")
    if entry.location:
        lines.append(f"LOCATION:{_escape(entry.location)}")
    lines.append(f"ORGANIZER;CN={_escape(entry.organizer_name or 'Invigorate Health')}:mailto:{organizer}")
    lines.append(f"ATTENDEE;CN={_escape(attendee_name or attendee_email)};ROLE=REQ-PARTICIPANT;PARTSTAT=ACCEPTED;RSVP=FALSE:mailto:{attendee_email}")
    lines.append("STATUS:CANCELLED" if method == "CANCEL" else "STATUS:CONFIRMED")
    lines += ["TRANSP:OPAQUE", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


def send_email(recipient: str, subject: str, text: str, ics: str, method: str) -> None:
    """Plain text + the invitation as text/calendar (method in the content type, which Outlook and Gmail need) + an invite.ics attachment."""
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, organizer_address(), recipient
    msg.set_content(text)
    msg.add_alternative(ics, subtype="calendar", params={"method": method})
    msg.add_attachment(ics.encode("utf-8"), maintype="application", subtype="ics", filename="invite.ics")
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as smtp:
        smtp.starttls()
        smtp.login(settings.email_user, settings.email_pass)
        smtp.send_message(msg)


def _latest(db: Session, uid: str, email: str) -> CalendarInvite | None:
    return (db.query(CalendarInvite).filter(CalendarInvite.uid == uid, CalendarInvite.recipient_email == email)
            .order_by(CalendarInvite.created_at.desc(), CalendarInvite.sequence.desc()).first())


def when_text(start_utc: datetime, zone: str | None) -> str:
    """The start as people there read it ("17 Dec 2026, 09:00 IST"). The attached calendar file stays in UTC, which calendars convert themselves."""
    try:
        local = start_utc.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone)) if zone else None
    except Exception:
        local = None
    if local is None:
        return start_utc.strftime("%d %b %Y, %H:%M UTC")
    name = local.tzname() or "UTC"
    if name[:1] in "+-":                               # zones without letters: show the offset
        offset = local.strftime("%z")
        name = f"UTC{offset[:3]}:{offset[3:]}"
    return f"{local.strftime('%d %b %Y, %H:%M')} {name}"


_CONFIRMED = {"service_booking": "Your booking is confirmed.", "service_slot": "Your booking is confirmed.", "event": "Your event registration is confirmed.",
              "event_session": "Your event registration is confirmed.", "training_session": "Your course enrolment is confirmed.",
              "training_lesson": "Your course enrolment is confirmed."}


def _text(entry: Entry, method: str) -> tuple[str, str]:
    when = when_text(entry.start_utc, entry.time_zone)
    if method == "CANCEL":
        return f"Cancelled: {entry.title}", f"{entry.title} on {when} has been cancelled. Open the Invigorate Health app for the details and any refund."
    return f"Invitation: {entry.title}", (f"{entry.title}\n{when}\n{entry.customer_description}\n\n{_CONFIRMED.get(entry.resource_type, 'Your place is confirmed.')} "
                                          "This invitation keeps your calendar up to date.\nSign in to the app with this e-mail address to see it.")


def _send(db: Session, entry: Entry, email: str, name: str | None, method: str, sequence: int, fingerprint: str | None) -> CalendarInvite:
    row = CalendarInvite(tenant_id=entry.tenant_id, uid=entry.uid, recipient_email=email, resource_type=entry.resource_type, resource_id=entry.resource_id,
                         scope=entry.scope, method=method, sequence=sequence, fingerprint=fingerprint, status="pending", attempts=0, created_at=_now(),
                         title=entry.title[:255], starts_at=entry.start_utc)
    db.add(row)
    db.flush()
    _attempt(db, row, entry, name)
    return row


def _attempt(db: Session, row: CalendarInvite, entry: Entry, name: str | None) -> None:
    subject, text = _text(entry, row.method)
    try:
        send_email(row.recipient_email, subject, text, build_ics(entry, row.recipient_email, name, row.method, row.sequence), row.method)
        row.status, row.sent_at, row.last_error = "sent", _now(), None
    except Exception as exc:                         # SMTP refused, unreachable, or not configured: kept and retried
        row.status, row.last_error = "failed", f"{type(exc).__name__}: {exc}"[:500]
        logger.warning("calendar invitation %s to %s failed: %s", row.method, row.recipient_email, row.last_error)
    row.attempts = (row.attempts or 0) + 1
    db.commit()


def apply(db: Session, entries: list[Entry]) -> dict:
    """Send what each customer is missing. Repeating it sends nothing new."""
    from app.services.calendar_sync import invitations_enabled

    done = {"requests": 0, "cancels": 0, "failed": 0}
    if not entries:
        return done
    if not invitations_enabled(db, entries[0].tenant_id):
        return done
    now = _now()
    for entry in entries:
        if entry.end_utc <= now:
            continue                                                       # past: nothing to put in a calendar
        fp = entry.fingerprint("customer")
        for person in entry.attendees:
            email = (person.email or "").strip().lower()
            if not email:
                continue
            last = _latest(db, entry.uid, email)
            wanted = entry.active and person.active
            if wanted and (last is None or last.method == "CANCEL" or last.fingerprint != fp):
                row = _send(db, entry, email, person.name, "REQUEST", (last.sequence + 1) if last else 0, fp)
                done["requests" if row.status == "sent" else "failed"] += 1
            elif not wanted and last is not None and last.method == "REQUEST" and last.status == "sent":
                row = _send(db, entry, email, person.name, "CANCEL", last.sequence + 1, fp)
                done["cancels" if row.status == "sent" else "failed"] += 1
    return done


def retry_failed(db: Session) -> dict:
    """The finance job: the latest invitation of a customer that failed is sent again (it is still the right one: a newer change would be newer)."""
    from app.services import calendar_sync

    done = {"retried": 0, "sent": 0}
    rows = (db.query(CalendarInvite).filter(CalendarInvite.status == "failed", CalendarInvite.attempts < settings.CALENDAR_INVITE_MAX_ATTEMPTS)
            .order_by(CalendarInvite.created_at).limit(50).all())
    for row in rows:
        latest = _latest(db, row.uid, row.recipient_email)
        if latest is None or latest.id != row.id:
            continue
        owner = {"service_booking": "service_booking", "event": "event", "event_session": "event", "training_session": "training",
                 "training_lesson": "training"}.get(row.resource_type)
        entry = None
        if owner == "training":
            from app.models.training_model import TrainingLiveSession

            if row.resource_type == "training_lesson":
                candidates = calendar_sync.entries_for(db, "training", row.resource_id)
            else:
                live = db.get(TrainingLiveSession, row.resource_id)
                candidates = calendar_sync.entries_for(db, "training", live.training_id) if live is not None else []
        elif owner == "service_booking":
            from app.models.service_booking_model import ServiceBooking
            from app.services.schedule_entries import booking_invite_entry

            booking = db.get(ServiceBooking, row.resource_id)
            candidates = [booking_invite_entry(db, booking)] if booking is not None else []
        else:
            candidates = calendar_sync.entries_for(db, "event", row.resource_id) if owner else []
        entry = next((e for e in candidates if e.uid == row.uid), None)
        if entry is None:
            continue
        done["retried"] += 1
        _attempt(db, row, entry, None)
        done["sent"] += int(row.status == "sent")
    return done


def log(db: Session, tenant_id, *, status: str | None, page: int, page_size: int) -> dict:
    query = db.query(CalendarInvite).filter(CalendarInvite.tenant_id == tenant_id)
    if status:
        query = query.filter(CalendarInvite.status == status)
    total = query.count()
    rows = query.order_by(CalendarInvite.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [{"id": str(r.id), "recipient_email": r.recipient_email, "method": r.method, "sequence": r.sequence, "resource_type": r.resource_type,
                       "resource_id": str(r.resource_id), "scope": r.scope or None, "status": r.status, "attempts": r.attempts, "last_error": r.last_error,
                       "sent_at": r.sent_at, "created_at": r.created_at} for r in rows], "total": total, "page": page, "page_size": page_size}
