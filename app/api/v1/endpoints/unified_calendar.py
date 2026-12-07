"""The unified calendar: Service appointments, Event sessions and Training live sessions in one feed (app/services/unified_calendar.py)."""
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.calendar_schema import UnifiedCalendarFeed
from app.services import service_booking_service as bookings
from app.services import unified_calendar

router = APIRouter(tags=["Calendar"])


@router.get("", response_model=UnifiedCalendarFeed, summary="Unified calendar: appointments, event sessions and training sessions",
            description="Day / Week / Month views. Every entry that overlaps the local days `date_from`..`date_to` (inclusive, at most 62) in `timezone`. "
                        "Who sees what comes from the role: Enterprise Admin = the business (narrow with `enterprise_id`); Provider = only their own "
                        "appointments, the live sessions of trainings they instruct, and the event sessions they are the linked speaker of "
                        "(`event_session`) with the parent event's whole period (`event`); Super Admin = every business (narrow with `tenant_id` / "
                        "`enterprise_id`). Customers get 403. Group listings (events, trainings, group service slots) are one entry per session with "
                        "attendee counts. Cancelled entries are left out unless `include_cancelled`. 422 RANGE_TOO_LONG / TOO_MANY_ENTRIES / INVALID_TIMEZONE.")
def unified_calendar_feed(
    request: Request,
    date_from: date = Query(..., description="First local day (YYYY-MM-DD)"),
    date_to: date = Query(..., description="Last local day, inclusive"),
    timezone: str | None = Query(None, description="IANA time zone for the days and the times shown. Default Asia/Kolkata"),
    modules: str | None = Query(None, description="Comma separated: service,event,training. Default: all"),
    enterprise_id: UUID | None = Query(None),
    tenant_id: UUID | None = Query(None, description="Super Admin only"),
    provider_id: UUID | None = Query(None, description="Appointments of this Provider / sessions of this instructor or linked speaker"),
    service_id: UUID | None = Query(None),
    event_id: UUID | None = Query(None),
    training_id: UUID | None = Query(None),
    include_cancelled: bool = Query(False),
    db: Session = Depends(get_db),
    user: dict = Depends(get_current_user),
):
    actor = bookings.actor_from(db, user, extract_access_token(request))
    wanted = [m.strip().lower() for m in modules.split(",") if m.strip()] if modules else None
    return unified_calendar.feed(db, actor, date_from=date_from, date_to=date_to, tz_name=timezone, modules=wanted,
                                 tenant_id=tenant_id if actor.role == "super_admin" else None, enterprise_id=enterprise_id, provider_id=provider_id,
                                 service_id=service_id, event_id=event_id, training_id=training_id, include_cancelled=include_cancelled)
