"""After a booking, an Event or a Training changes: update the business's external calendar and the customers' calendar invitations.

The booking / event / training services call these with ids, after their own change is committed. The work (calls to Google / Microsoft,
e-mails) runs in the background on its own database session, so a slow or failing integration never slows down or undoes the change.
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)


def _dispatch(fn, *args) -> None:
    def runner():
        from app.db.database import SessionLocal

        try:
            with SessionLocal() as db:
                fn(db, *args)
        except Exception:
            logger.exception("calendar sync / invitations failed")

    threading.Thread(target=runner, daemon=True).start()


def _booking(db, booking_id) -> None:
    from app.models.service_booking_model import ServiceBooking
    from app.services import calendar_invites, calendar_sync
    from app.services.schedule_entries import booking_invite_entry

    calendar_sync.sync(db, "service_booking", booking_id)
    booking = db.get(ServiceBooking, booking_id)
    if booking is not None:
        calendar_invites.apply(db, [booking_invite_entry(db, booking)])


def _event(db, event_id) -> None:
    from app.services import calendar_invites, calendar_sync

    calendar_sync.sync(db, "event", event_id)
    calendar_invites.apply(db, [e for e in calendar_sync.entries_for(db, "event", event_id) if e.uid])


def _training(db, training_id) -> None:
    from app.models.training_model import Training
    from app.services import calendar_invites, calendar_sync, training_live_lessons

    training = db.get(Training, training_id)
    if training is not None:
        training_live_lessons.reconcile(db, training)          # the Live lessons' meetings, so the entries below carry their links
    calendar_sync.sync(db, "training", training_id)
    calendar_invites.apply(db, calendar_sync.entries_for(db, "training", training_id))


def booking_changed(booking_id) -> None:
    """Confirmed, rescheduled, cancelled (also: completed / no-show, which changes nothing in a calendar)."""
    if booking_id:
        _dispatch(_booking, booking_id)


def event_changed(event_id) -> None:
    """Published, edited (schedule, venue, sessions), cancelled; or a registration confirmed / cancelled."""
    if event_id:
        _dispatch(_event, event_id)


def training_changed(training_id) -> None:
    """Published, a live session added / changed, cancelled; or an enrolment confirmed / cancelled."""
    if training_id:
        _dispatch(_training, training_id)
