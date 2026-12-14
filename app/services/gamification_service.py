"""Gamification (docs/gamification-api.md).

`record()` is the one entry point the rest of the platform calls when something worth rewarding happens. It is idempotent (the same event
reported twice counts once), never raises, and does nothing when GAMIFICATION_ENABLED is off. Points, badges and levels are all derived from
the ledger, so a Super Admin changing a rule or a badge changes what happens from then on; points already awarded are never taken back.
"""
import logging
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.gamification_model import GamificationBadge, GamificationPoint, GamificationProfile, GamificationRule, GamificationUserBadge
from app.services.review_common import public_name
from app.services.service_booking_service import Actor

logger = logging.getLogger(__name__)

# event_key: (label, points, daily_limit)
DEFAULT_RULES = {
    "appointment_completed": ("Completed an appointment", 20, None),
    "review_approved": ("Had a review published", 10, 5),
    "feedback_sent": ("Sent feedback or a suggestion", 5, 3),
    "feedback_response": ("Answered a feedback form", 2, 5),
    "program_checkin": ("Checked in to a program", 5, 5),
    "event_attended": ("Attended an event", 15, None),
    "course_completed": ("Completed a course", 30, None),
}
# code: (name, description, metric, event_key, threshold)
DEFAULT_BADGES = {
    "first_appointment": ("First appointment", "Completed your first appointment", "count", "appointment_completed", 1),
    "regular": ("Regular", "Completed 5 appointments", "count", "appointment_completed", 5),
    "reviewer": ("Reviewer", "Had 3 reviews published", "count", "review_approved", 3),
    "helper": ("Helper", "Sent 3 pieces of feedback", "count", "feedback_sent", 3),
    "bronze": ("Bronze", "Earned 100 points", "points", None, 100),
    "silver": ("Silver", "Earned 500 points", "points", None, 500),
    "gold": ("Gold", "Earned 1000 points", "points", None, 1000),
}
PERIODS = {"all": None, "month": 30, "week": 7}


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _now() -> datetime:
    return datetime.utcnow()


# ---------------------------------------------------------------- rules and badges (defaults + overrides)

def rules(db: Session) -> dict[str, dict]:
    out = {k: {"event_key": k, "label": v[0], "points": v[1], "daily_limit": v[2], "active": True, "custom": False} for k, v in DEFAULT_RULES.items()}
    for row in db.query(GamificationRule).all():
        out[row.event_key] = {"event_key": row.event_key, "label": row.label, "points": row.points, "daily_limit": row.daily_limit, "active": row.active, "custom": True}
    return out


def badges(db: Session) -> dict[str, dict]:
    out = {k: {"code": k, "name": v[0], "description": v[1], "metric": v[2], "event_key": v[3], "threshold": v[4], "active": True, "custom": False}
           for k, v in DEFAULT_BADGES.items()}
    for row in db.query(GamificationBadge).all():
        out[row.code] = {"code": row.code, "name": row.name, "description": row.description, "metric": row.metric, "event_key": row.event_key,
                         "threshold": row.threshold, "active": row.active, "custom": True}
    return out


def save_rule(db: Session, actor: Actor, event_key: str, body) -> dict:
    _require_super_admin(actor)
    row = db.get(GamificationRule, event_key)
    if row is None:
        row = GamificationRule(event_key=event_key)
        db.add(row)
    row.label, row.points, row.daily_limit, row.active, row.updated_by = body.label, body.points, body.daily_limit, body.active, actor.id
    db.commit()
    return rules(db)[event_key]


def save_badge(db: Session, actor: Actor, code: str, body) -> dict:
    _require_super_admin(actor)
    if body.metric == "count" and not body.event_key:
        raise _err(422, "EVENT_KEY_REQUIRED", "A badge that counts events needs an event_key")
    row = db.get(GamificationBadge, code)
    if row is None:
        row = GamificationBadge(code=code)
        db.add(row)
    row.name, row.description, row.metric, row.threshold, row.active, row.updated_by = body.name, body.description, body.metric, body.threshold, body.active, actor.id
    row.event_key = body.event_key if body.metric == "count" else None
    db.commit()
    return badges(db)[code]


def _require_super_admin(actor: Actor) -> None:
    if actor.role != "super_admin":
        raise _err(403, "SUPER_ADMIN_ONLY", "Only a Super Admin can change gamification rules")


# ---------------------------------------------------------------- recording events

def record(db: Session, *, user_id, event_key: str, source_id, display_name: str | None = None, tenant_id=None) -> dict | None:
    """Award the points the rule for `event_key` is worth, once per (person, event, source). Returns what was awarded, or None (switched off, no such
    rule, rule inactive, daily limit reached, already awarded, or any failure: callers never have to guard this)."""
    if not settings.GAMIFICATION_ENABLED or user_id is None or source_id is None:
        return None
    try:
        user_id = UUID(str(user_id))
        rule = rules(db).get(event_key)
        if rule is None or not rule["active"] or rule["points"] <= 0:
            return None
        source = str(source_id)[:64]
        if db.query(GamificationPoint.id).filter_by(user_id=user_id, event_key=event_key, source_id=source).first():
            return None
        if rule["daily_limit"]:
            today = _now().replace(hour=0, minute=0, second=0, microsecond=0)
            if db.query(GamificationPoint).filter(GamificationPoint.user_id == user_id, GamificationPoint.event_key == event_key,
                                                  GamificationPoint.created_at >= today).count() >= rule["daily_limit"]:
                return None
        db.add(GamificationPoint(user_id=user_id, event_key=event_key, source_id=source, points=rule["points"]))
        profile = db.get(GamificationProfile, user_id)
        if profile is None:
            profile = GamificationProfile(user_id=user_id, total_points=0, show_on_leaderboard=True)
            db.add(profile)
        profile.total_points = (profile.total_points or 0) + rule["points"]
        if public_name(display_name):
            profile.display_name = public_name(display_name)[:120]
        if tenant_id and not profile.tenant_id:
            profile.tenant_id = tenant_id
        db.flush()
        earned = _award_badges(db, user_id, profile.total_points)
        db.commit()
    except IntegrityError:
        db.rollback()                                            # the same event arrived twice at once: the other one counted
        return None
    except Exception:
        logger.exception("gamification could not record %s", event_key)
        try:
            db.rollback()
        except Exception:
            pass
        return None
    for badge in earned:
        _tell(db, user_id, f"New badge: {badge['name']}", badge["description"] or "", badge["code"])
    return {"event_key": event_key, "points": rule["points"], "total_points": profile.total_points, "new_badges": [b["code"] for b in earned]}


def _award_badges(db: Session, user_id: UUID, total: int) -> list[dict]:
    have = {code for (code,) in db.query(GamificationUserBadge.badge_code).filter_by(user_id=user_id).all()}
    counts = dict(db.query(GamificationPoint.event_key, func.count(GamificationPoint.id)).filter_by(user_id=user_id).group_by(GamificationPoint.event_key).all())
    new = []
    for badge in badges(db).values():
        if not badge["active"] or badge["code"] in have:
            continue
        value = total if badge["metric"] == "points" else counts.get(badge["event_key"], 0)
        if value >= badge["threshold"]:
            db.add(GamificationUserBadge(user_id=user_id, badge_code=badge["code"]))
            new.append(badge)
    return new


def _tell(db: Session, user_id: UUID, title: str, message: str, code: str) -> None:
    try:
        from app.services.notification_service import create_automatic_notification

        create_automatic_notification(db, title=title, message=message, category="gamification", user_ids=[user_id], metadata={"badge": code}, channels=["in_app"])
    except Exception:
        logger.exception("gamification notification failed")
        try:
            db.rollback()
        except Exception:
            pass


def record_from_admin(db: Session, actor: Actor, body) -> dict:
    """A Super Admin (or the system that owns an outside activity) reports an event for a person."""
    _require_super_admin(actor)
    if body.event_key not in rules(db):
        raise _err(422, "UNKNOWN_EVENT", f"There is no rule for {body.event_key}. Create one first with PUT /gamification/admin/rules/{{event_key}}")
    done = record(db, user_id=body.user_id, event_key=body.event_key, source_id=body.source_id or uuid4().hex, display_name=body.display_name)
    return {"awarded": done is not None, "result": done}


# ---------------------------------------------------------------- reading

def _level(total: int) -> dict:
    size = max(1, settings.GAMIFICATION_LEVEL_POINTS)
    return {"level": total // size + 1, "points_into_level": total % size, "points_to_next_level": size - total % size}


def me(db: Session, actor: Actor) -> dict:
    profile = db.get(GamificationProfile, actor.id)
    total = profile.total_points if profile else 0
    owned = {code: at for code, at in db.query(GamificationUserBadge.badge_code, GamificationUserBadge.awarded_at).filter_by(user_id=actor.id).all()}
    catalogue = badges(db)
    return {
        "enabled": settings.GAMIFICATION_ENABLED, "total_points": total, **_level(total), "show_on_leaderboard": profile.show_on_leaderboard if profile else True,
        "rank": _rank(db, profile) if profile and profile.show_on_leaderboard else None,
        "badges": [{**catalogue[c], "earned": True, "awarded_at": at} for c, at in sorted(owned.items(), key=lambda i: i[1]) if c in catalogue],
        "next_badges": [b for b in catalogue.values() if b["active"] and b["code"] not in owned][:5],
    }


def _rank(db: Session, profile: GamificationProfile) -> int:
    return db.query(GamificationProfile).filter(GamificationProfile.show_on_leaderboard.is_(True), GamificationProfile.total_points > profile.total_points).count() + 1


def settings_update(db: Session, actor: Actor, show: bool) -> dict:
    profile = db.get(GamificationProfile, actor.id)
    if profile is None:
        profile = GamificationProfile(user_id=actor.id, total_points=0, display_name=public_name(actor.name), tenant_id=actor.tenant_id)
        db.add(profile)
    profile.show_on_leaderboard = show
    db.commit()
    return me(db, actor)


def my_points(db: Session, actor: Actor, page: int, page_size: int) -> dict:
    query = db.query(GamificationPoint).filter_by(user_id=actor.id)
    labels = {k: v["label"] for k, v in rules(db).items()}
    rows = query.order_by(GamificationPoint.created_at.desc(), GamificationPoint.id).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [{"event_key": r.event_key, "label": labels.get(r.event_key, r.event_key), "points": r.points, "source_id": r.source_id, "created_at": r.created_at} for r in rows],
            "total": query.count(), "page": page, "page_size": page_size}


def leaderboard(db: Session, actor: Actor | None, period: str, limit: int) -> dict:
    days = PERIODS[period]
    if days is None:
        score = GamificationProfile.total_points
        query = (db.query(GamificationProfile.user_id, GamificationProfile.display_name, score)
                 .filter(GamificationProfile.show_on_leaderboard.is_(True), GamificationProfile.total_points > 0))
    else:
        score = func.sum(GamificationPoint.points)
        query = (db.query(GamificationProfile.user_id, GamificationProfile.display_name, score)
                 .join(GamificationPoint, GamificationPoint.user_id == GamificationProfile.user_id)
                 .filter(GamificationProfile.show_on_leaderboard.is_(True), GamificationPoint.created_at >= _now() - timedelta(days=days))
                 .group_by(GamificationProfile.user_id, GamificationProfile.display_name))
    rows = query.order_by(score.desc(), GamificationProfile.user_id).limit(limit).all()
    entries, previous, rank = [], None, 0
    for position, (user_id, name, points) in enumerate(rows, start=1):
        if points != previous:
            rank, previous = position, points
        entries.append({"rank": rank, "display_name": name or "Member", "points": int(points), "is_me": bool(actor and user_id == actor.id)})
    return {"period": period, "entries": entries}
