"""App usage and navigation insights (docs/usage-analytics.md).

Events are stored against the signed-in person's id so that "how many people used this" is exact and so that one person can see and erase their own data. Nothing the
person typed is recorded: only screen names, what was tapped and a few short values. A person can opt out (their events are then dropped) and delete what was recorded.
"""
from collections import Counter
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.usage_model import UsageConsent, UsageEvent
from app.services.service_booking_service import Actor

PERSONAL_KEYS = ("email", "mail", "phone", "mobile", "name", "password", "token", "secret", "address", "dob", "birth", "aadhaar", "ssn", "card", "otp", "query", "text", "message")
MAX_ROWS_FOR_PATHS = 50000


def _now() -> datetime:
    return datetime.utcnow()


def _require_super_admin(actor: Actor) -> None:
    if actor.role != "super_admin":
        raise HTTPException(403, {"code": "SUPER_ADMIN_ONLY", "message": "Only a Super Admin can see usage insights"})


def clean_properties(raw: dict | None) -> dict | None:
    out = {}
    for key, value in (raw or {}).items():
        k = str(key)[:40]
        if any(p in k.lower() for p in PERSONAL_KEYS) or len(out) >= 10:
            continue
        if isinstance(value, bool) or isinstance(value, (int, float)):
            out[k] = value
        elif isinstance(value, str):
            out[k] = value[:100]
    return out or None


def allowed(db: Session, user_id) -> bool:
    row = db.get(UsageConsent, user_id)
    return row is None or row.allowed


def record(db: Session, actor: Actor, body) -> dict:
    if not settings.ANALYTICS_ENABLED or not allowed(db, actor.id):
        return {"accepted": 0, "dropped": len(body.events), "enabled": settings.ANALYTICS_ENABLED}
    now = _now()
    for i, e in enumerate(body.events):
        stamp = now + timedelta(microseconds=i)                                       # the order of the array is the order it happened in, when times are equal
        when = e.occurred_at.replace(tzinfo=None) if e.occurred_at and e.occurred_at.tzinfo is None else (e.occurred_at.astimezone(__import__("datetime").timezone.utc).replace(tzinfo=None) if e.occurred_at else None)
        if when is None or abs(when - now) > timedelta(hours=24):
            when = stamp
        db.add(UsageEvent(user_id=actor.id, tenant_id=actor.tenant_id, session_id=body.session_id, event_type=e.event_type, screen=e.screen, target=e.target,
                          properties=clean_properties(e.properties), platform=body.platform, app_version=body.app_version, occurred_at=when, created_at=stamp))
    db.commit()
    return {"accepted": len(body.events), "dropped": 0, "enabled": True}


def set_consent(db: Session, actor: Actor, value: bool) -> dict:
    row = db.get(UsageConsent, actor.id)
    if row is None:
        row = UsageConsent(user_id=actor.id)
        db.add(row)
    row.allowed = value
    db.commit()
    return {"allowed": value, "collection_enabled": settings.ANALYTICS_ENABLED}


def get_consent(db: Session, actor: Actor) -> dict:
    return {"allowed": allowed(db, actor.id), "collection_enabled": settings.ANALYTICS_ENABLED}


def erase_mine(db: Session, actor: Actor) -> dict:
    n = db.query(UsageEvent).filter(UsageEvent.user_id == actor.id).delete(synchronize_session=False)
    db.commit()
    return {"deleted": n}


def purge(db: Session, actor: Actor) -> dict:
    _require_super_admin(actor)
    n = db.query(UsageEvent).filter(UsageEvent.occurred_at < _now() - timedelta(days=settings.ANALYTICS_RETENTION_DAYS)).delete(synchronize_session=False)
    db.commit()
    return {"deleted": n, "older_than_days": settings.ANALYTICS_RETENTION_DAYS}


# ---------------------------------------------------------------- insights (Super Admin)

def _since(days: int) -> datetime:
    return _now() - timedelta(days=days)


def _top(db: Session, column, days: int, *filters, limit: int = 15) -> list[dict]:
    rows = (db.query(column, func.count(UsageEvent.id), func.count(func.distinct(UsageEvent.user_id))).filter(UsageEvent.occurred_at >= _since(days), *filters)
            .group_by(column).order_by(func.count(UsageEvent.id).desc(), column).limit(limit).all())
    return [{"name": name, "events": events, "users": users} for name, events, users in rows]


def summary(db: Session, actor: Actor, days: int) -> dict:
    _require_super_admin(actor)
    base = db.query(UsageEvent).filter(UsageEvent.occurred_at >= _since(days))
    events = base.count()
    users = base.with_entities(func.count(func.distinct(UsageEvent.user_id))).scalar() or 0
    sessions = base.with_entities(func.count(func.distinct(UsageEvent.session_id))).scalar() or 0
    views = base.filter(UsageEvent.event_type == "screen_view").count()
    per_day: dict = {}
    for when, user in base.with_entities(UsageEvent.occurred_at, UsageEvent.user_id).all():
        d = per_day.setdefault(when.date().isoformat(), [0, set()])
        d[0] += 1
        d[1].add(user)
    return {
        "days": days, "events": events, "users": users, "sessions": sessions, "errors": base.filter(UsageEvent.event_type == "error").count(),
        "screens_per_session": round(views / sessions, 2) if sessions else None,
        "top_screens": _top(db, UsageEvent.screen, days, UsageEvent.event_type == "screen_view", UsageEvent.screen.isnot(None)),
        "top_features": _top(db, UsageEvent.target, days, UsageEvent.event_type.in_(("feature_used", "tap")), UsageEvent.target.isnot(None)),
        "platforms": _top(db, UsageEvent.platform, days, UsageEvent.platform.isnot(None)),
        "per_day": [{"date": d, "events": v[0], "users": len(v[1])} for d, v in sorted(per_day.items())],
    }


def navigation(db: Session, actor: Actor, days: int, limit: int) -> dict:
    """Which screen people go to from which, in each session's own order. Looks at the most recent 50,000 screen views."""
    _require_super_admin(actor)
    rows = (db.query(UsageEvent.session_id, UsageEvent.screen).filter(UsageEvent.event_type == "screen_view", UsageEvent.screen.isnot(None), UsageEvent.occurred_at >= _since(days))
            .order_by(UsageEvent.session_id, UsageEvent.occurred_at, UsageEvent.created_at, UsageEvent.id).limit(MAX_ROWS_FOR_PATHS).all())
    paths: dict = {}
    for session, screen in rows:
        paths.setdefault(session, []).append(screen)
    moves, entries, exits = Counter(), Counter(), Counter()
    for screens in paths.values():
        entries[screens[0]] += 1
        exits[screens[-1]] += 1
        for a, b in zip(screens, screens[1:]):
            if a != b:
                moves[(a, b)] += 1
    return {"days": days, "sessions": len(paths),
            "transitions": [{"from_screen": a, "to_screen": b, "count": n} for (a, b), n in sorted(moves.items(), key=lambda i: (-i[1], i[0]))[:limit]],
            "entry_screens": [{"name": s, "events": n, "users": n} for s, n in entries.most_common(limit)],
            "exit_screens": [{"name": s, "events": n, "users": n} for s, n in exits.most_common(limit)]}
