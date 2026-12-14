"""The customer feedback loop: configurable feedback templates, the pop-up that asks for them, one-tap answers and short questionnaires (docs/feedback-loop.md).

The app calls POST /feedback/prompts/next when something happens (a trigger such as after_appointment). It gets back at most one template to show, never one the
person already answered, dismissed too often, or was shown recently. The answer goes to POST /feedback/prompts/{key}/respond.
"""
import logging
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.form_builder import fields as form_fields
from app.models.feedback_model import FeedbackPromptEvent, FeedbackResponse, FeedbackTemplate
from app.services.service_booking_service import Actor

logger = logging.getLogger(__name__)

QUESTION_TYPES = ("radio", "dropdown", "checkbox", "number", "short_text", "long_text")
MAX_QUESTIONS = 3


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def _now() -> datetime:
    return datetime.utcnow()


def _require_super_admin(actor: Actor) -> None:
    if actor.role != "super_admin":
        raise _err(403, "SUPER_ADMIN_ONLY", "Only a Super Admin can manage feedback templates")


def related_key(related_type: str | None, related_id: str | None) -> str:
    return f"{related_type or 'item'}:{related_id}"[:110] if related_id else ""


# ---------------------------------------------------------------- templates (Super Admin)

def _clean_questions(raw: list, kind: str) -> list[dict]:
    errors: list = []
    if not 1 <= len(raw) <= MAX_QUESTIONS:
        raise _err(422, "QUESTION_COUNT", f"A template has 1 to {MAX_QUESTIONS} questions")
    if kind == "quick" and len(raw) != 1:
        raise _err(422, "QUICK_NEEDS_ONE_QUESTION", "A quick (one-tap) template has exactly one question; use kind questionnaire for more")
    out, keys = [], set()
    for i, item in enumerate(raw):
        field = form_fields.normalize_field(item, path=f"questions[{i}]", errors=errors)
        if field is None:
            continue
        if field["type"] not in QUESTION_TYPES:
            errors.append(form_fields.err(f"questions[{i}].type", "INVALID_TYPE", f"A feedback question is one of: {', '.join(QUESTION_TYPES)}"))
        if kind == "quick" and field["type"] not in ("radio", "dropdown", "number"):
            errors.append(form_fields.err(f"questions[{i}].type", "NOT_ONE_TAP", "A quick template is answered with one tap: use radio, dropdown or number (a rating)"))
        if field["key"] in keys:
            errors.append(form_fields.err(f"questions[{i}].key", "DUPLICATE_KEY", "Two questions have the same key"))
        keys.add(field["key"])
        field["order"] = i + 1
        out.append(field)
    if errors:
        raise _err(422, "INVALID_QUESTIONS", "Some questions are not valid", errors=errors)
    return out


def save_template(db: Session, actor: Actor, key: str, body) -> FeedbackTemplate:
    _require_super_admin(actor)
    if body.starts_at and body.ends_at and body.ends_at <= body.starts_at:
        raise _err(422, "INVALID_WINDOW", "ends_at must be after starts_at")
    questions = _clean_questions([q.model_dump(exclude_none=True) if hasattr(q, "model_dump") else q for q in body.questions], body.kind)
    row = db.query(FeedbackTemplate).filter_by(key=key).first()
    if row is None:
        row = FeedbackTemplate(key=key, created_by=actor.id)
        db.add(row)
    elif row.questions:
        old = {q["key"]: q["type"] for q in row.questions}
        for q in questions:
            if q["key"] in old and old[q["key"]] != q["type"] and db.query(FeedbackResponse.id).filter_by(template_id=row.id).first():
                raise _err(422, "TYPE_IMMUTABLE", f"Question {q['key']} already has answers: its type cannot change. Add a new question instead")
    row.title, row.intro, row.kind, row.trigger, row.questions = body.title, body.intro, body.kind, body.trigger, questions
    row.active, row.cooldown_days, row.max_dismissals, row.starts_at, row.ends_at = body.active, body.cooldown_days, body.max_dismissals, body.starts_at, body.ends_at
    db.commit()
    db.refresh(row)
    return row


def list_templates(db: Session, actor: Actor) -> list[FeedbackTemplate]:
    _require_super_admin(actor)
    return db.query(FeedbackTemplate).order_by(FeedbackTemplate.trigger, FeedbackTemplate.key).all()


def get_template(db: Session, key: str) -> FeedbackTemplate:
    row = db.query(FeedbackTemplate).filter_by(key=key).first()
    if row is None:
        raise _err(404, "TEMPLATE_NOT_FOUND", "That feedback template does not exist")
    return row


def _is_open(t: FeedbackTemplate, now: datetime) -> bool:
    return t.active and (t.starts_at is None or t.starts_at <= now) and (t.ends_at is None or now < t.ends_at)


def view(t: FeedbackTemplate) -> dict:
    return {"key": t.key, "title": t.title, "intro": t.intro, "kind": t.kind, "trigger": t.trigger, "questions": t.questions,
            "active": t.active, "cooldown_days": t.cooldown_days, "max_dismissals": t.max_dismissals, "starts_at": t.starts_at, "ends_at": t.ends_at}


# ---------------------------------------------------------------- asking

def answered(db: Session, user_id: UUID, t: FeedbackTemplate, rkey: str, now: datetime) -> bool:
    query = db.query(FeedbackResponse).filter(FeedbackResponse.template_id == t.id, FeedbackResponse.user_id == user_id)
    if rkey:
        return query.filter(FeedbackResponse.related_type == rkey.split(":", 1)[0], FeedbackResponse.related_id == rkey.split(":", 1)[1]).first() is not None
    return query.filter(FeedbackResponse.created_at >= now - timedelta(days=t.cooldown_days)).first() is not None


def next_prompt(db: Session, actor: Actor, *, trigger: str, related_type: str | None, related_id: str | None) -> dict | None:
    """The one template to show now, or None. Showing it is recorded (that is what the minimum gap and the snooze count from)."""
    now = _now()
    gap = now - timedelta(hours=settings.FEEDBACK_PROMPT_MIN_GAP_HOURS)
    if db.query(FeedbackPromptEvent.id).filter(FeedbackPromptEvent.user_id == actor.id, FeedbackPromptEvent.action == "shown", FeedbackPromptEvent.created_at >= gap).first():
        return None
    rkey = related_key(related_type, related_id)
    snooze = now - timedelta(hours=settings.FEEDBACK_PROMPT_SNOOZE_HOURS)
    for t in db.query(FeedbackTemplate).filter(FeedbackTemplate.trigger == trigger).order_by(FeedbackTemplate.created_at, FeedbackTemplate.id).all():
        if not _is_open(t, now) or answered(db, actor.id, t, rkey, now):
            continue
        history = db.query(FeedbackPromptEvent).filter(FeedbackPromptEvent.user_id == actor.id, FeedbackPromptEvent.template_id == t.id, FeedbackPromptEvent.related_key == rkey,
                                                       FeedbackPromptEvent.action == "dismissed")
        if history.count() >= t.max_dismissals or history.filter(FeedbackPromptEvent.created_at >= snooze).first():
            continue
        db.add(FeedbackPromptEvent(user_id=actor.id, template_id=t.id, related_key=rkey, action="shown"))
        db.commit()
        return {**view(t), "related_type": related_type, "related_id": related_id}
    return None


def dismiss(db: Session, actor: Actor, key: str, related_type: str | None, related_id: str | None) -> dict:
    t = get_template(db, key)
    db.add(FeedbackPromptEvent(user_id=actor.id, template_id=t.id, related_key=related_key(related_type, related_id), action="dismissed"))
    db.commit()
    return {"dismissed": True}


# ---------------------------------------------------------------- answering

def respond(db: Session, actor: Actor, key: str, body) -> dict:
    now = _now()
    t = get_template(db, key)
    if not _is_open(t, now):
        raise _err(409, "TEMPLATE_CLOSED", "This feedback form is not open")
    rkey = related_key(body.related_type, body.related_id)
    if answered(db, actor.id, t, rkey, now):
        raise _err(409, "ALREADY_ANSWERED", "You have already answered this")
    errors: list = []
    answers: dict = {}
    unknown = sorted(set(body.answers) - {q["key"] for q in t.questions})
    for k in unknown:
        errors.append(form_fields.err(f"answers.{k}", "UNKNOWN_QUESTION", "There is no such question"))
    for q in t.questions:
        value = body.answers.get(q["key"])
        if form_fields.is_empty(value):
            if q.get("required", False):
                errors.append(form_fields.err(f"answers.{q['key']}", "REQUIRED", f"{q['label']} is required"))
            continue
        cleaned = form_fields.validate_value(q, value, f"answers.{q['key']}", errors)
        if cleaned is not None:
            answers[q["key"]] = cleaned
    if not errors and not answers:
        errors.append(form_fields.err("answers", "EMPTY", "Answer at least one question"))
    if errors:
        raise _err(422, "INVALID_ANSWERS", "Some answers are not valid", errors=errors)
    row = FeedbackResponse(template_id=t.id, template_key=t.key, user_id=actor.id, tenant_id=actor.tenant_id, answers=answers, related_type=body.related_type,
                           related_id=body.related_id, platform=body.platform)
    db.add(row)
    db.commit()
    from app.services import gamification_service

    reward = gamification_service.record(db, user_id=actor.id, event_key="feedback_response", source_id=row.id, display_name=actor.name, tenant_id=actor.tenant_id)
    return {"saved": True, "points_awarded": reward["points"] if reward else 0, "new_badges": reward["new_badges"] if reward else []}


# ---------------------------------------------------------------- results (Super Admin)

def results(db: Session, actor: Actor, key: str, *, since: datetime | None = None) -> dict:
    _require_super_admin(actor)
    t = get_template(db, key)
    query = db.query(FeedbackResponse).filter(FeedbackResponse.template_id == t.id)
    if since:
        query = query.filter(FeedbackResponse.created_at >= since)
    rows = query.order_by(FeedbackResponse.created_at.desc()).all()
    per_question = []
    for q in t.questions:
        values = [r.answers.get(q["key"]) for r in rows if r.answers.get(q["key"]) is not None]
        item = {"key": q["key"], "label": q["label"], "type": q["type"], "answered": len(values)}
        if q["type"] in ("radio", "dropdown"):
            labels = {o["value"]: o["label"] for o in q.get("options", [])}
            counts: dict = {}
            for v in values:
                counts[v] = counts.get(v, 0) + 1
            item["distribution"] = [{"value": o["value"], "label": o["label"], "count": counts.get(o["value"], 0)} for o in q.get("options", [])]
        elif q["type"] == "checkbox":
            counts = {}
            for v in values:
                for x in (v if isinstance(v, list) else [v]):
                    counts[x] = counts.get(x, 0) + 1
            item["distribution"] = [{"value": o["value"], "label": o["label"], "count": counts.get(o["value"], 0)} for o in q.get("options", [])]
        elif q["type"] == "number":
            nums = [float(v) for v in values]
            item["average"] = round(sum(nums) / len(nums), 2) if nums else None
            item["minimum"], item["maximum"] = (min(nums), max(nums)) if nums else (None, None)
        else:
            item["recent_texts"] = [str(v) for v in values[:20]]                   # anonymous: no name or user id is returned
        per_question.append(item)
    shown = db.query(func.count(FeedbackPromptEvent.id)).filter(FeedbackPromptEvent.template_id == t.id, FeedbackPromptEvent.action == "shown").scalar() or 0
    dismissed = db.query(func.count(FeedbackPromptEvent.id)).filter(FeedbackPromptEvent.template_id == t.id, FeedbackPromptEvent.action == "dismissed").scalar() or 0
    return {"key": t.key, "title": t.title, "responses": len(rows), "shown": shown, "dismissed": dismissed,
            "response_rate": round(len(rows) / shown, 3) if shown else None, "questions": per_question}


# ---------------------------------------------------------------- inviting from the platform's own events

def invite(db: Session, *, user_id, trigger: str, related_type: str, related_id) -> bool:
    """After something happens (an appointment completes), tell the person there is a short form to fill in: a bottom notification that opens it.
    Only when an open template exists for the trigger and they have not answered it. Never raises."""
    try:
        uid = UUID(str(user_id))
        now = _now()
        rkey = related_key(related_type, str(related_id))
        for t in db.query(FeedbackTemplate).filter(FeedbackTemplate.trigger == trigger).all():
            if _is_open(t, now) and not answered(db, uid, t, rkey, now):
                from app.services.notification_service import create_automatic_notification

                create_automatic_notification(db, title=t.title, message=t.intro or "Tell us how it went. It takes a few seconds.", category="feedback", user_ids=[uid],
                                              metadata={"placement": "bottom", "action": {"type": "feedback_prompt", "template": t.key, "related_type": related_type,
                                                                                           "related_id": str(related_id)}}, channels=["in_app", "push"])
                return True
    except Exception:
        logger.exception("could not invite feedback for %s", trigger)
        try:
            db.rollback()
        except Exception:
            pass
    return False
