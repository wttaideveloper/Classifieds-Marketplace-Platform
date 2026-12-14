from datetime import datetime

from fastapi import APIRouter, Body, Depends, Path, Query, Request
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.feedback_schema import (
    DismissBody, DismissOut, NextPromptBody, NextPromptOut, RespondBody, RespondOut, TemplateBody, TemplateOut, TemplateResults,
)
from app.services import feedback_prompts as svc
from app.services.service_booking_service import actor_from

router = APIRouter(tags=["Customer feedback loop"])


def _actor(request: Request, db: Session, user: dict):
    return actor_from(db, user, extract_access_token(request))


def _key():
    return Path(..., pattern="^[a-z][a-z0-9_]{1,39}$")


@router.post("/prompts/next", response_model=NextPromptOut, summary="Is there a feedback pop-up to show now?",
             description="The app calls it when something happens (`trigger`, e.g. after_appointment, with `related_type` / `related_id` for what it was about). Returns one template or `prompt: null`. "
                         "Never a form the person already answered, dismissed too often (`max_dismissals`) or in the last 24 hours (FEEDBACK_PROMPT_SNOOZE_HOURS), and at most one pop-up per person "
                         "every 12 hours (FEEDBACK_PROMPT_MIN_GAP_HOURS). Calling it counts as showing it.")
def next_prompt(request: Request, payload: NextPromptBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return {"prompt": svc.next_prompt(db, _actor(request, db, user), trigger=payload.trigger, related_type=payload.related_type, related_id=payload.related_id)}


@router.get("/prompts/{key}", response_model=TemplateOut, summary="One open feedback form (when a feedback notification is tapped)")
def get_prompt(request: Request, key: str = _key(), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    _actor(request, db, user)
    template = svc.get_template(db, key)
    if not svc._is_open(template, svc._now()):
        raise svc._err(404, "TEMPLATE_NOT_FOUND", "That feedback template does not exist")
    return svc.view(template)


@router.post("/prompts/{key}/respond", response_model=RespondOut, status_code=201, summary="Answer a feedback form",
             description="One tap = `{\"answers\": {\"experience\": \"great\"}}`. Answers are checked against the form's questions (422 `INVALID_ANSWERS` with `errors`). "
                         "A thing (`related_id`) can be answered once (409 `ALREADY_ANSWERED`). Earns gamification points.")
def respond(request: Request, key: str = _key(), payload: RespondBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.respond(db, _actor(request, db, user), key, payload)


@router.post("/prompts/{key}/dismiss", response_model=DismissOut, summary="'Not now'",
             description="Hides it for 24 hours; after `max_dismissals` it is not shown again for that thing.")
def dismiss(request: Request, key: str = _key(), payload: DismissBody = Body(default_factory=DismissBody), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.dismiss(db, _actor(request, db, user), key, payload.related_type, payload.related_id)


@router.get("/templates", response_model=list[TemplateOut], summary="All feedback templates (Super Admin)")
def list_templates(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return [svc.view(t) for t in svc.list_templates(db, _actor(request, db, user))]


@router.put("/templates/{key}", response_model=TemplateOut, summary="Create or change a feedback template (Super Admin)",
            description="1 to 3 questions in the form-builder field model. A `quick` template has one question answered with one tap (radio, dropdown, or a number rating); a `questionnaire` has up to three of "
                        "radio, dropdown, checkbox, number, short_text, long_text. A question that has answers keeps its type. Switch one off with `active: false`.")
def put_template(request: Request, key: str = _key(), payload: TemplateBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.view(svc.save_template(db, _actor(request, db, user), key, payload))


@router.get("/templates/{key}/results", response_model=TemplateResults, summary="What people answered (Super Admin)",
            description="Anonymous: counts per option, the average of a rating, and the latest free-text answers without names. `since` limits to answers from then on.")
def template_results(request: Request, key: str = _key(), since: datetime | None = Query(None), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.results(db, _actor(request, db, user), key, since=since)
