from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.usage_schema import ConsentBody, ConsentOut, ErasedOut, Navigation, PurgedOut, UsageAccepted, UsageBatch, UsageSummary
from app.services import usage_analytics as svc
from app.services.service_booking_service import actor_from

router = APIRouter(tags=["Usage analytics"])


def _actor(request: Request, db: Session, user: dict):
    return actor_from(db, user, extract_access_token(request))


@router.post("/events", response_model=UsageAccepted, status_code=202, summary="Send app usage events",
             description="The app batches up to 50 events (screen_view, tap, feature_used, search, error) with one random `session_id` per launch. Store screen names and what was tapped, never text the person typed. "
                         "If collection is off or the person opted out, events are dropped and `dropped` says so.")
def events(request: Request, payload: UsageBatch = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.record(db, _actor(request, db, user), payload)


@router.get("/consent", response_model=ConsentOut, summary="Am I part of usage insights?")
def get_consent(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.get_consent(db, _actor(request, db, user))


@router.put("/consent", response_model=ConsentOut, summary="Opt in or out of usage insights", description="Opting out drops future events. Past events stay until `DELETE /analytics/me`.")
def put_consent(request: Request, payload: ConsentBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.set_consent(db, _actor(request, db, user), payload.allowed)


@router.delete("/me", response_model=ErasedOut, summary="Delete the usage events recorded about me")
def erase_mine(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.erase_mine(db, _actor(request, db, user))


@router.get("/admin/summary", response_model=UsageSummary, summary="Usage summary (Super Admin)",
            description="Events, people, sessions, errors, screens per session, the most used screens and features, platform split and a per-day trend, for the last `days`.")
def summary(request: Request, days: int = Query(7, ge=1, le=90), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.summary(db, _actor(request, db, user), days)


@router.get("/admin/navigation", response_model=Navigation, summary="How people move between screens (Super Admin)",
            description="The most common screen-to-screen moves, and the screens sessions start and end on.")
def navigation(request: Request, days: int = Query(7, ge=1, le=90), limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.navigation(db, _actor(request, db, user), days, limit)


@router.post("/admin/purge", response_model=PurgedOut, summary="Delete usage events past the retention period (Super Admin)",
             description="Deletes events older than ANALYTICS_RETENTION_DAYS (180). Safe to call from a schedule.")
def purge(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.purge(db, _actor(request, db, user))
