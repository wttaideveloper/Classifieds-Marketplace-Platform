"""Who may see how to join a Training online.

* Staff of the business that owns it, and a Super Admin: everything.
* A learner with an active, unexpired enrolment in a published or completed Training: everything except the lessons still locked for them.
* Everyone else: the same listing with the joining details empty.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

JOIN_FIELDS = ("meeting_link", "join_url", "meeting_id", "meeting_passcode", "access_information", "join_meta")


def _blank(value, locked: set | None, hidden: bool = False):
    """`locked` None hides everything; else only what is inside a lesson in `locked`."""
    if isinstance(value, dict):
        hidden = hidden or locked is None or str(value.get("id")) in locked
        return {k: None if hidden and k in JOIN_FIELDS else _blank(v, locked, hidden) for k, v in value.items()}
    if isinstance(value, list):
        return [_blank(v, locked, hidden) for v in value]
    return value


class Viewer:
    """One caller (None when not signed in), for one request."""

    def __init__(self, db: Session, user: dict | None, access_token: str | None = None):
        self.db, self.user, self.access_token = db, user or {}, access_token
        self._tenant: tuple | None = None

    def _super_admin(self) -> bool:
        from app.services.super_admin_identity import profile_status_is_active

        return self.user.get("role") == "super_admin" and profile_status_is_active(self.user)

    def _staff_tenant(self):
        if self._tenant is None:
            from app.core.auth_context import resolve_auth_tenant_id_with_db

            tenant = None
            if self.user.get("role") in ("admin", "provider"):
                try:
                    tenant = resolve_auth_tenant_id_with_db(self.db, self.user, access_token=self.access_token)
                except HTTPException:
                    tenant = None
            self._tenant = (tenant,)
        return self._tenant[0]

    def owns(self, training) -> bool:
        from app.repository.training_repo import training_belongs_to

        if self._super_admin():
            return True
        return training_belongs_to(training, self._staff_tenant())

    def _enrolment(self, training):
        from app.models.training_model import TrainingEnrolment
        from app.services.meeting_service import TRAINING_ENROLMENT_STATUSES, TRAINING_VISIBLE_STATUSES

        email = (self.user.get("email") or "").strip().lower()
        if not email or training.status not in TRAINING_VISIBLE_STATUSES:
            return None
        rows = self.db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == training.id, func.lower(TrainingEnrolment.participant_email) == email,
                                                       TrainingEnrolment.status.in_(TRAINING_ENROLMENT_STATUSES)).all()
        return next((row for row in rows if not (row.access_expires_at and row.access_expires_at < datetime.utcnow())), None)

    def can_join(self, training) -> bool:
        return self.owns(training) or self._enrolment(training) is not None

    def _locked(self, training, enrolment) -> set:
        from app.models.training_model import TrainingProgress
        from app.services.training_service import _lesson_is_accessible

        progress = self.db.query(TrainingProgress).filter(TrainingProgress.training_id == training.id,
                                                          func.lower(TrainingProgress.participant_email) == enrolment.participant_email.strip().lower()).first()
        done = {str(x) for x in ((progress.lessons_completed if progress else None) or [])}
        return {str(item.get("id")) for section in training.sections or [] if isinstance(section, dict)
                for item in section.get("lessons") or section.get("items") or []
                if isinstance(item, dict) and not _lesson_is_accessible(item, done, enrolment, training)[0]}

    def redact(self, training, payload):
        """`payload` (a dict, list or response model about `training`) as this caller may see it."""
        if self.owns(training):
            return payload
        enrolment = self._enrolment(training)
        locked = self._locked(training, enrolment) if enrolment is not None else None
        if isinstance(payload, BaseModel):
            return type(payload).model_validate(_blank(payload.model_dump(), locked))
        return _blank(payload, locked)


def listing(viewer: Viewer, training, item: dict) -> dict:
    """A row of a list or search result: only the owning business sees joining details there; learners get them inside the course."""
    return item if viewer.owns(training) else _blank(item, None)
