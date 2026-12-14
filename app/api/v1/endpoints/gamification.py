from typing import Literal

from fastapi import APIRouter, Body, Depends, Path, Query, Request
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.gamification_schema import (
    BadgeBody, BadgeOut, EventBody, EventResult, Leaderboard, MyGamification, PointsPage, RuleBody, RuleOut, SettingsBody,
)
from app.services import gamification_service as svc
from app.services.service_booking_service import actor_from

router = APIRouter(tags=["Gamification"])


def _code():
    return Path(..., pattern="^[a-z][a-z0-9_]{1,39}$", description="Lower case letters, digits and underscores")


def _actor(request: Request, db: Session, user: dict):
    return actor_from(db, user, extract_access_token(request))


@router.get("/me", response_model=MyGamification, summary="My points, level, rank and badges")
def my_progress(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.me(db, _actor(request, db, user))


@router.put("/me/settings", response_model=MyGamification, summary="Show or hide me on the leaderboard",
            description="Hidden people still earn points and badges; they just do not appear on the leaderboard and have no rank.")
def my_settings(request: Request, payload: SettingsBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.settings_update(db, _actor(request, db, user), payload.show_on_leaderboard)


@router.get("/me/points", response_model=PointsPage, summary="My points history", description="Newest first: what earned each award.")
def my_points(request: Request, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.my_points(db, _actor(request, db, user), page, page_size)


@router.get("/leaderboard", response_model=Leaderboard, summary="The leaderboard",
            description="`period` = all | month (last 30 days) | week (last 7 days). Only people who have not hidden themselves; ties share a rank. Shows a display name, never an email address.")
def leaderboard(request: Request, period: Literal["all", "month", "week"] = "all", limit: int = Query(20, ge=1, le=100), db: Session = Depends(get_db),
                user: dict = Depends(get_current_user)):
    return svc.leaderboard(db, _actor(request, db, user), period, limit)


@router.get("/badges", response_model=list[BadgeOut], summary="The badges that can be earned")
def badge_catalogue(db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return [b for b in svc.badges(db).values() if b["active"]]


@router.get("/admin/rules", response_model=list[RuleOut], summary="What each event is worth (Super Admin)",
            description="The built-in defaults, with any override a Super Admin has saved.")
def list_rules(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    svc._require_super_admin(_actor(request, db, user))
    return list(svc.rules(db).values())


@router.put("/admin/rules/{event_key}", response_model=RuleOut, summary="Set what an event is worth (Super Admin)",
            description="Creates or changes the rule. Applies from now on; points already awarded are kept. A new key can then be reported with POST /admin/events.")
def put_rule(request: Request, event_key: str = _code(), payload: RuleBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.save_rule(db, _actor(request, db, user), event_key, payload)


@router.get("/admin/badges", response_model=list[BadgeOut], summary="Every badge, including switched-off ones (Super Admin)")
def list_all_badges(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    svc._require_super_admin(_actor(request, db, user))
    return list(svc.badges(db).values())


@router.put("/admin/badges/{code}", response_model=BadgeOut, summary="Create or change a badge (Super Admin)",
            description="`metric` count: awarded after `threshold` awards of `event_key`. `metric` points: awarded at `threshold` total points. Switch one off with `active: false`.")
def put_badge(request: Request, code: str = _code(), payload: BadgeBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.save_badge(db, _actor(request, db, user), code, payload)


@router.post("/admin/events", response_model=EventResult, summary="Report an event for a person (Super Admin)",
             description="For activity this platform cannot see itself (for example the system that owns the rewards programme). Needs an existing rule for `event_key`. "
                         "The same `source_id` reported twice counts once.")
def report_event(request: Request, payload: EventBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.record_from_admin(db, _actor(request, db, user), payload)
