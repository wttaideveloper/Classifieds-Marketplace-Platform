from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.dependencies import extract_access_token, get_current_user
from app.db.database import get_db
from app.schemas.feedback_schema import (
    CommentBody, FeedbackCreate, FeedbackOut, FeedbackPage, FeedbackSummary, FeedbackUpdate, Kind, Severity, Status,
)
from app.services import feedback_service as svc
from app.services.service_booking_service import actor_from

router = APIRouter(tags=["Feedback and defect reports"])


def _actor(request: Request, db: Session, user: dict):
    return actor_from(db, user, extract_access_token(request))


@router.post("", response_model=FeedbackOut, status_code=201, summary="Send feedback, a suggestion or a defect report",
             description="Any signed-in person. A defect can carry a `severity` (default medium), steps, expected and actual results, a `context` (platform, app version, device, page) "
                         "and up to 5 `attachments` (urls of files uploaded with POST /uploads). Feedback can carry a `rating` of 1 to 5. High and critical defects alert the "
                         "Super Admins. 20 reports an hour per person (429 `TOO_MANY_REPORTS`).")
def create_report(request: Request, payload: FeedbackCreate = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.create(db, _actor(request, db, user), payload, access_token=extract_access_token(request))


@router.get("/mine", response_model=FeedbackPage, summary="My reports",
            description="What I sent, newest first, with the team's latest reply (`last_reply`). The team's internal notes and `assignee` are never shown.")
def my_reports(request: Request, kind: Kind | None = None, status_filter: Status | None = Query(None, alias="status"), page: int = Query(1, ge=1),
               page_size: int = Query(20, ge=1, le=100), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.list_mine(db, _actor(request, db, user), kind=kind, status=status_filter, page=page, page_size=page_size)


@router.get("/admin", response_model=FeedbackPage, summary="All reports (Super Admin)",
            description="Filters: `kind`, `status`, `open_only` (new, triaged, in progress), `severity`, `category`, `tenant_id`, `assignee`, `q` (title, text, reference, reporter), "
                        "`date_from` / `date_to` (when it was sent). Newest first.")
def all_reports(request: Request, kind: Kind | None = None, status_filter: Status | None = Query(None, alias="status"), open_only: bool = False, severity: Severity | None = None,
                category: str | None = None, tenant_id: UUID | None = None, assignee: str | None = None, q: str | None = Query(None, max_length=200),
                date_from: datetime | None = None, date_to: datetime | None = None, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.list_all(db, _actor(request, db, user), kind=kind, status=status_filter, open_only=open_only, severity=severity, category=category, tenant_id=tenant_id,
                        assignee=assignee, q=q, date_from=date_from, date_to=date_to, page=page, page_size=page_size)


@router.get("/admin/summary", response_model=FeedbackSummary, summary="Counts for the feedback dashboard (Super Admin)",
            description="Totals by kind and status, open defects by severity, the average feedback rating, the last 7 days and the age of the oldest open report.")
def report_summary(request: Request, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.summary(db, _actor(request, db, user))


@router.get("/{item_id}", response_model=FeedbackOut, summary="One report with its history",
            description="The person who sent it, or a Super Admin (anyone else: 404). The person sees only the history meant for them.")
def get_report(request: Request, item_id: UUID, db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.get(db, _actor(request, db, user), item_id)


@router.post("/{item_id}/comments", response_model=FeedbackOut, summary="Add to a report",
             description="The person who sent it adds detail (409 once the report is resolved or closed). A Super Admin replies to them (`internal: false`, they are notified) "
                         "or leaves a note only the team sees (`internal: true`).")
def comment_on_report(request: Request, item_id: UUID, payload: CommentBody = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.comment(db, _actor(request, db, user), item_id, payload, access_token=extract_access_token(request))


@router.patch("/{item_id}", response_model=FeedbackOut, summary="Triage a report (Super Admin)",
              description="Change `status`, `severity` (defects), `assignee`, `category`; `duplicate_of` goes with status duplicate; `note` is kept internally; `reply` is sent to the "
                          "person. They are notified when the report is resolved, closed, declined (wont_fix) or a duplicate, and when you reply. Every change is in the history.")
def triage_report(request: Request, item_id: UUID, payload: FeedbackUpdate = Body(...), db: Session = Depends(get_db), user: dict = Depends(get_current_user)):
    return svc.update(db, _actor(request, db, user), item_id, payload, access_token=extract_access_token(request))
