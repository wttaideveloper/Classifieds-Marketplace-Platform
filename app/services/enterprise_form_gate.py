"""Which setup form a business without an Enterprise gets.

    assigned   the Super Admin chose a form for it: that form, at the version saved then
    basic      the built-in four fields (what setup asked before): chosen for it, or nothing chosen and none is required of it
    waiting    a form is required and none has been chosen yet: no Enterprise can be created

Backward compatibility: nothing is required until ENTERPRISE_FORM_REQUIRED_FROM is set. From then on it is required of new businesses only:
one that Auth says was created earlier, or that was registered as `basic`, carries on as before. Existing Enterprises are never affected.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.enterprise_form_model import EnterpriseFormAssignment as Assignment

ASSIGNED, BASIC, WAITING = "assigned", "basic", "waiting"


def _moment(value) -> datetime | None:
    """A naive UTC time from an ISO string; None when it is not one."""
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is None else moment.astimezone(timezone.utc).replace(tzinfo=None)


def required_of(profile: dict | None) -> bool:
    start = _moment(settings.ENTERPRISE_FORM_REQUIRED_FROM)
    if start is None:
        return False
    created = _moment((profile or {}).get("createdAt") or (profile or {}).get("created_at"))
    return (created or datetime.utcnow()) >= start          # no creation date from Auth: judged as of now


def assignment_of(db: Session, tenant: UUID) -> Assignment | None:
    return db.query(Assignment).filter(Assignment.tenant_id == tenant).populate_existing().first()


def decide(db: Session, tenant: UUID, profile: dict | None) -> tuple[str, Assignment | None]:
    row = assignment_of(db, tenant)
    if row is not None and row.status != "awaiting_assignment":
        return (ASSIGNED if row.version_id else BASIC), row
    return (WAITING if required_of(profile) else BASIC), row


def record_waiting(db: Session, tenant: UUID, profile: dict | None, email: str | None) -> None:
    """So the Super Admin can see who is waiting. Safe to call on every visit."""
    from sqlalchemy.exc import IntegrityError

    row = assignment_of(db, tenant)
    name = str((profile or {}).get("name") or "")[:255] or None
    if row is None:
        db.add(Assignment(tenant_id=tenant, status="awaiting_assignment", business_name=name, contact_email=email, requested_at=datetime.utcnow()))
    elif row.requested_at is None:
        row.requested_at, row.business_name, row.contact_email = datetime.utcnow(), name, email
    elif email and not row.contact_email:
        row.contact_email = email
    else:
        return
    try:
        db.commit()
    except IntegrityError:          # another request of the same business recorded it first
        db.rollback()
