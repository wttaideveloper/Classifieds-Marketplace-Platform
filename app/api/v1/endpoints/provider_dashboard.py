from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.provider_dashboard_schema import PatientHistory, PatientPage, ProviderDashboard, ProviderInsights
from app.services import provider_dashboard as svc
from app.services import provider_insights
from app.services.service_booking_service import actor_from

router = APIRouter(tags=["Provider dashboard"])


@router.get(
    "/me/dashboard", response_model=ProviderDashboard, summary="My dashboard (Provider or Enterprise Admin)",
    description=(
        "One call for the provider web dashboard. A Provider sees their own appointments, services and conversations; an Enterprise Admin sees their whole business "
        "(`scope` says which). Blocks: `appointments` (today, next 7 days, waiting for payment, cancellation and reschedule requests, the next 5 appointments), "
        "`last_30_days` (completed, cancelled, no-show, earnings per currency: never added across currencies), `services`, `reviews` (approved average, awaiting moderation) "
        "and `messages` (open conversations, unread notifications). `timezone` (IANA, default Asia/Kolkata) decides what 'today' is. Anyone else: 403 PROVIDER_OR_ADMIN_ONLY."
    ),
)
def my_dashboard(request: Request, timezone: str | None = Query(None, description="IANA zone, e.g. Asia/Kolkata"), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.build(db, actor_from(db, user, extract_access_token(request)), tz_name=timezone)


@router.get(
    "/me/insights", response_model=ProviderInsights, summary="Patient insights at three levels of detail (Provider or Enterprise Admin)",
    description=(
        "`level=summary`: patients (new, returning), appointments (completed, no-show, rates) and repeat patients. `standard` adds the breakdowns for charts: by status, service, weekday, hour, a trend "
        "(daily, or weekly past 31 days) and earnings per currency. `detailed` adds the 10 most-seen patients by name. `days` 7 to 365; `timezone` decides weekdays, hours and days. "
        "Derived from the provider's own bookings only; no health records."
    ),
)
def my_insights(request: Request, days: int = Query(30, ge=7, le=365), level: Literal["summary", "standard", "detailed"] = "standard", timezone: str | None = Query(None),
                db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_insights.insights(db, actor_from(db, user, extract_access_token(request)), days=days, level=level, tz_name=timezone)


@router.get("/me/patients", response_model=PatientPage, summary="My patients (Provider or Enterprise Admin)",
            description="People with an account who booked with the provider, most-seen first, with visit counts, first, last and next appointment and what they paid per currency. `q` searches the name.")
def my_patients(request: Request, q: str | None = Query(None, max_length=100), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_insights.patient_rollup(db, actor_from(db, user, extract_access_token(request)), q=q, page=page, page_size=page_size)


@router.get("/me/patients/{patient_id}", response_model=PatientHistory, summary="One patient's appointments with me (Provider or Enterprise Admin)",
            description="404 `PATIENT_NOT_FOUND` for anyone the caller has no appointment with (including patients of other providers and other businesses).")
def my_patient(request: Request, patient_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return provider_insights.patient_history(db, actor_from(db, user, extract_access_token(request)), patient_id)
