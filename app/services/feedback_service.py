"""Feedback, suggestions and defect reports (docs/feedback-and-defect-reports.md).

Any signed-in person reports; only they and the platform's Super Admins can read a report. The team triages it (status, severity, who has it),
replies to the person, and keeps internal notes that person never sees. Every change is kept in the item's history.
"""
import logging
import uuid
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.feedback_model import CLOSED, OPEN, FeedbackEvent, FeedbackItem
from app.services.service_booking_service import Actor

logger = logging.getLogger(__name__)

NOTIFY_SUBMITTER = ("resolved", "closed", "wont_fix", "duplicate")          # outcomes the person is told about; progress is theirs to look up
LOUD = ("high", "critical")
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _now() -> datetime:
    return datetime.utcnow()


def _require_super_admin(actor: Actor) -> None:
    if actor.role != "super_admin":
        raise _err(403, "SUPER_ADMIN_ONLY", "Only the platform team can manage feedback and defect reports")


def _event(db: Session, item: FeedbackItem, actor: Actor | None, action: str, *, from_value=None, to_value=None, message=None, visible: bool = True) -> FeedbackEvent:
    row = FeedbackEvent(item_id=item.id, action=action, actor_id=actor.id if actor else None, actor_role=actor.role if actor else "system", actor_name=actor.name if actor else None,
                        from_value=from_value, to_value=to_value, message=message, visible_to_submitter=visible)
    db.add(row)
    return row


# ---------------------------------------------------------------- views

def _events(db: Session, item: FeedbackItem, *, team: bool) -> list[FeedbackEvent]:
    query = db.query(FeedbackEvent).filter(FeedbackEvent.item_id == item.id)
    if not team:
        query = query.filter(FeedbackEvent.visible_to_submitter.is_(True))
    return query.order_by(FeedbackEvent.created_at, FeedbackEvent.id).all()


def view(db: Session, item: FeedbackItem, actor: Actor, *, history: bool = False) -> dict:
    team = actor.role == "super_admin"
    out = {c.name: getattr(item, c.name) for c in FeedbackItem.__table__.columns}
    out["attachments"] = list(item.attachments or [])
    replies = [e for e in _events(db, item, team=False) if e.action == "comment" and e.actor_role == "super_admin"]
    out["last_reply"] = replies[-1].message if replies else None
    if not team:
        out["assignee"] = None
    if history:
        out["history"] = _events(db, item, team=team)
    return out


def _get(db: Session, actor: Actor, item_id: UUID) -> FeedbackItem:
    item = db.get(FeedbackItem, item_id)
    if item is None or (actor.role != "super_admin" and item.submitted_by != actor.id):
        raise _err(404, "FEEDBACK_NOT_FOUND", "That report was not found")
    return item


def get(db: Session, actor: Actor, item_id: UUID) -> dict:
    return view(db, _get(db, actor, item_id), actor, history=True)


# ---------------------------------------------------------------- reporting

def create(db: Session, actor: Actor, body, *, access_token: str | None = None) -> dict:
    recent = db.query(FeedbackItem).filter(FeedbackItem.submitted_by == actor.id, FeedbackItem.created_at >= _now() - timedelta(hours=1)).count()
    if recent >= settings.FEEDBACK_MAX_PER_HOUR:
        raise _err(429, "TOO_MANY_REPORTS", f"You can send {settings.FEEDBACK_MAX_PER_HOUR} reports an hour. Please try again later.")
    item = FeedbackItem(
        reference="FB-" + uuid.uuid4().hex[:8].upper(), kind=body.kind, title=body.title, description=body.description, category=body.category,
        severity=(body.severity or "medium") if body.kind == "defect" else None, rating=body.rating, steps_to_reproduce=body.steps_to_reproduce,
        expected_result=body.expected_result, actual_result=body.actual_result, context=body.context, attachments=body.attachments or [],
        related_type=body.related_type, related_id=body.related_id, submitted_by=actor.id, submitter_name=actor.name, submitter_email=actor.email,
        submitter_role=actor.role, tenant_id=actor.tenant_id, status="new")
    db.add(item)
    db.flush()
    _event(db, item, actor, "created", to_value="new")
    db.commit()
    db.refresh(item)
    from app.services import gamification_service

    gamification_service.record(db, user_id=item.submitted_by, event_key="feedback_sent", source_id=item.id, display_name=item.submitter_name, tenant_id=item.tenant_id)
    if item.kind == "defect" and item.severity in LOUD:
        _tell_the_team(db, item, access_token)
    return view(db, item, actor, history=True)


def comment(db: Session, actor: Actor, item_id: UUID, body, *, access_token: str | None = None) -> dict:
    item = _get(db, actor, item_id)
    team = actor.role == "super_admin"
    if body.internal and not team:
        raise _err(403, "SUPER_ADMIN_ONLY", "Only the platform team can write internal notes")
    if not team and item.status in CLOSED:
        raise _err(409, "FEEDBACK_CLOSED", f"This report is {item.status.replace('_', ' ')}. Send a new report if there is more to say.")
    _event(db, item, actor, "note" if body.internal else "comment", message=body.message, visible=not body.internal)
    item.updated_at = _now()
    db.commit()
    if team and not body.internal:
        _tell_the_submitter(db, item, "Reply to your report", body.message, access_token)
    return view(db, item, actor, history=True)


# ---------------------------------------------------------------- the team

def update(db: Session, actor: Actor, item_id: UUID, body, *, access_token: str | None = None) -> dict:
    _require_super_admin(actor)
    item = _get(db, actor, item_id)
    data = body.model_dump(exclude_unset=True)
    if ("status" in data and data["status"] is None) or ("severity" in data and data["severity"] is None):
        raise _err(422, "INVALID_CHANGE", "status and severity cannot be empty")
    if data.get("severity") and item.kind != "defect":
        raise _err(422, "SEVERITY_ONLY_FOR_DEFECTS", "Only a defect has a severity")
    status = data.get("status")
    if status == "duplicate":
        original = db.get(FeedbackItem, data.get("duplicate_of")) if data.get("duplicate_of") else None
        if original is None or original.id == item.id:
            raise _err(422, "DUPLICATE_OF_REQUIRED", "Say which other report this repeats (duplicate_of)")
    elif data.get("duplicate_of"):
        raise _err(422, "DUPLICATE_OF_NOT_ALLOWED", "duplicate_of goes with status duplicate")

    changed = status_changed = False
    if status and status != item.status:
        _event(db, item, actor, "status", from_value=item.status, to_value=status, visible=True)
        item.status = status
        item.resolved_at = _now() if status in CLOSED else None
        item.duplicate_of = data.get("duplicate_of") if status == "duplicate" else None
        changed = status_changed = True
    if data.get("severity") and data["severity"] != item.severity:
        _event(db, item, actor, "severity", from_value=item.severity, to_value=data["severity"], visible=False)
        item.severity = data["severity"]
        changed = True
    if "assignee" in data and (data["assignee"] or None) != item.assignee:
        _event(db, item, actor, "assignee", from_value=item.assignee, to_value=data["assignee"] or None, visible=False)
        item.assignee = data["assignee"] or None
        changed = True
    if data.get("category") and data["category"] != item.category:
        item.category = data["category"]
        changed = True
    if data.get("note"):
        _event(db, item, actor, "note", message=data["note"], visible=False)
        changed = True
    reply = (data.get("reply") or "").strip()
    if reply:
        _event(db, item, actor, "comment", message=reply, visible=True)
        changed = True
    if changed:
        item.updated_at = _now()
    db.commit()
    db.refresh(item)
    if reply or (status_changed and item.status in NOTIFY_SUBMITTER):
        headline = f"Your report is {item.status.replace('_', ' ')}" if status_changed and item.status in NOTIFY_SUBMITTER else "Reply to your report"
        _tell_the_submitter(db, item, headline, reply or f"{item.reference}: {item.title}", access_token)
    return view(db, item, actor, history=True)


# ---------------------------------------------------------------- lists

def _paged(query, page: int, page_size: int):
    return query.offset((page - 1) * page_size).limit(page_size).all()


def list_mine(db: Session, actor: Actor, *, kind=None, status=None, page=1, page_size=20) -> dict:
    query = db.query(FeedbackItem).filter(FeedbackItem.submitted_by == actor.id)
    if kind:
        query = query.filter(FeedbackItem.kind == kind)
    if status:
        query = query.filter(FeedbackItem.status == status)
    total = query.count()
    rows = _paged(query.order_by(FeedbackItem.created_at.desc(), FeedbackItem.id), page, page_size)
    return {"items": [view(db, r, actor) for r in rows], "total": total, "page": page, "page_size": page_size}


def list_all(db: Session, actor: Actor, *, kind=None, status=None, severity=None, category=None, tenant_id=None, assignee=None, q=None, open_only=False,
             date_from=None, date_to=None, page=1, page_size=20) -> dict:
    _require_super_admin(actor)
    query = db.query(FeedbackItem)
    if kind:
        query = query.filter(FeedbackItem.kind == kind)
    if status:
        query = query.filter(FeedbackItem.status == status)
    elif open_only:
        query = query.filter(FeedbackItem.status.in_(OPEN))
    if severity:
        query = query.filter(FeedbackItem.severity == severity)
    if category:
        query = query.filter(FeedbackItem.category == category)
    if tenant_id:
        query = query.filter(FeedbackItem.tenant_id == tenant_id)
    if assignee:
        query = query.filter(FeedbackItem.assignee == assignee)
    if date_from:
        query = query.filter(FeedbackItem.created_at >= date_from)
    if date_to:
        query = query.filter(FeedbackItem.created_at <= date_to)
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(func.lower(FeedbackItem.title).like(like), func.lower(FeedbackItem.description).like(like), func.lower(FeedbackItem.reference).like(like),
                                 func.lower(FeedbackItem.submitter_email).like(like), func.lower(FeedbackItem.submitter_name).like(like)))
    total = query.count()
    rows = _paged(query.order_by(FeedbackItem.created_at.desc(), FeedbackItem.id), page, page_size)
    return {"items": [view(db, r, actor) for r in rows], "total": total, "page": page, "page_size": page_size}


def summary(db: Session, actor: Actor) -> dict:
    _require_super_admin(actor)
    now = _now()
    week = now - timedelta(days=7)

    def counts(column, *filters):
        return {key or "none": n for key, n in db.query(column, func.count(FeedbackItem.id)).filter(*filters).group_by(column).all()}

    oldest = db.query(func.min(FeedbackItem.created_at)).filter(FeedbackItem.status.in_(OPEN)).scalar()
    by_status = counts(FeedbackItem.status)
    rating = db.query(func.avg(FeedbackItem.rating)).filter(FeedbackItem.kind == "feedback", FeedbackItem.rating.isnot(None)).scalar()
    return {
        "total": sum(by_status.values()), "open": sum(n for s, n in by_status.items() if s in OPEN), "by_kind": counts(FeedbackItem.kind), "by_status": by_status,
        "open_defects_by_severity": counts(FeedbackItem.severity, FeedbackItem.kind == "defect", FeedbackItem.status.in_(OPEN)),
        "average_rating": round(float(rating), 2) if rating is not None else None,
        "created_last_7_days": db.query(FeedbackItem).filter(FeedbackItem.created_at >= week).count(),
        "resolved_last_7_days": db.query(FeedbackItem).filter(FeedbackItem.resolved_at >= week).count(),
        "oldest_open_days": (now - oldest).days if oldest else None,
    }


# ---------------------------------------------------------------- telling people (never fails the request)

def _notify(db: Session, user_ids: list[UUID], title: str, message: str, item: FeedbackItem, tenant_id=None) -> None:
    if not user_ids:
        return
    try:
        from app.services.notification_service import create_automatic_notification

        create_automatic_notification(db, title=title, message=message, category="feedback", user_ids=user_ids, tenant_id=tenant_id,
                                      metadata={"feedback_id": str(item.id), "reference": item.reference, "kind": item.kind, "status": item.status}, channels=["in_app"])
    except Exception:
        logger.exception("feedback notification failed for %s", item.reference)
        try:
            db.rollback()
        except Exception:
            pass


def _tell_the_team(db: Session, item: FeedbackItem, access_token: str | None) -> None:
    try:
        from app.services.event_notification_service import resolve_platform_admin_user_ids

        ids = resolve_platform_admin_user_ids(access_token)
    except Exception:
        logger.exception("could not find the Super Admins to tell about %s", item.reference)
        return
    _notify(db, ids, f"{item.severity.title()} defect reported", f"{item.reference}: {item.title}", item)


def _tell_the_submitter(db: Session, item: FeedbackItem, title: str, message: str, access_token: str | None = None) -> None:
    _notify(db, [item.submitted_by], title, message[:500], item, item.tenant_id)
