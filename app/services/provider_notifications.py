"""Notifications about individual provider applications, and the 30 / 7 day expiry reminders.

Privacy: a message never carries an ID or licence number, a document, a link to one, or the reviewer's note (which may quote them). It says what
happened and sends the reader to the application. In-app and push go through the platform feed; e-mail goes over the platform SMTP settings.
Sent after the change is committed, from a background thread; a delivery failure never breaks the request. Each is claimed once by a unique key.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.physician_model import PhysicianApplication
from app.services import notification_idempotency

logger = logging.getLogger(__name__)

APPLICANT = {
    "submitted": ("Application received", "Your provider application was received and is waiting for review."),
    "changes_requested": ("Changes requested", "The reviewer asked for changes to your provider application. Open it to see what is needed."),
    "approved": ("Application approved", "Your provider application was approved."),
    "rejected": ("Application not approved", "Your provider application was not approved. Open it to see why."),
    "suspended": ("Account suspended", "Your provider account was suspended. Open your application to see why."),
    "reinstated": ("Account reinstated", "Your provider account was reinstated."),
}
EXPIRY_FIELDS = (("registration_expires_on", "professional registration"), ("certification_expires_on", "certification"), ("personal_id_expires_on", "identity document"))


def _dispatch(fn, *args) -> None:
    def runner():
        try:
            fn(*args)
        except Exception:
            logger.exception("provider notification delivery failed")

    threading.Thread(target=runner, name="provider-notification", daemon=True).start()


def _send_email(address: str, title: str, message: str) -> None:
    from app.services.notification_delivery_service import _send_email_notification

    if address and settings.email_user and settings.email_pass:
        _send_email_notification(address, title, message)


def deliver(db: Session, *, recipients: list[UUID], emails: list[str], category: str, title: str, message: str, application_id: UUID, link: str, key: str) -> bool:
    """One notification, once. False when it had already been sent or could not be."""
    from app.services.notification_service import create_automatic_notification

    if not notification_idempotency.claim(db, key):
        return False
    try:
        if recipients:
            create_automatic_notification(db, title=title, message=message, category=category, user_ids=recipients, tenant_id=None, channels=["in_app", "push"],
                                          metadata={"category": category, "entity_type": "provider_application", "entity_id": str(application_id),
                                                    "application_id": str(application_id), "deep_link": link})
    except Exception:
        logger.exception("%s not delivered in app (%s)", category, key)
        db.rollback()
        notification_idempotency.release(db, key)
        return False
    for address in emails:
        _send_email(address, title, message)
    return True


def _applicant_link(app_id) -> str:
    return settings.PROVIDER_DEEP_LINK_APPLICANT.replace("{application_id}", str(app_id))


def _deliver_status(application_id: str, what: str, access_token: str | None) -> None:
    from app.db.database import SessionLocal

    with SessionLocal() as db:
        app = db.get(PhysicianApplication, UUID(application_id))
        if app is None:
            return
        at = app.submitted_at if what == "submitted" else app.reviewed_at
        stamp = at.isoformat() if at else ""
        title, message = APPLICANT[what]
        deliver(db, recipients=[app.user_id], emails=[app.email] if app.email else [], category=f"provider_application_{what}", title=title, message=message,
                application_id=app.id, link=_applicant_link(app.id), key=f"provider_application_{what}:{app.id}:{stamp}")
        if what == "submitted":
            from app.services.event_notification_service import resolve_platform_admin_user_ids

            deliver(db, recipients=resolve_platform_admin_user_ids(access_token), emails=[], category="provider_application_queued",
                    title="New provider application", message="A provider application is waiting for review.", application_id=app.id,
                    link=settings.PROVIDER_DEEP_LINK_SUPER_ADMIN.replace("{application_id}", str(app.id)),
                    key=f"provider_application_queued:{app.id}:{stamp}")


def notify(application_id, what: str, *, access_token: str | None = None) -> None:
    """Call after the change has been committed."""
    _dispatch(_deliver_status, str(application_id), what, access_token)


def _deliver_portal_ready(application_id: str, status: str) -> None:
    from app.db.database import SessionLocal

    with SessionLocal() as db:
        app = db.get(PhysicianApplication, UUID(application_id))
        if app is None:
            return
        message = ("Your Enterprise Admin access is ready. Sign out and sign in again to use it." if status == "active" else
                   "Your Enterprise Admin access has been set up. Accept the invitation sent to your sign-in e-mail if you received one, then sign in.")
        deliver(db, recipients=[app.user_id], emails=[app.email] if app.email else [], category="provider_portal_access_ready", title="Enterprise Admin access",
                message=message, application_id=app.id, link=_applicant_link(app.id), key=f"provider_portal_access_ready:{app.id}")    # once, whichever comes first


def _deliver_portal_failed(application_id: str, access_token: str | None) -> None:
    from app.db.database import SessionLocal
    from app.services.event_notification_service import resolve_platform_admin_user_ids

    with SessionLocal() as db:
        app = db.get(PhysicianApplication, UUID(application_id))
        if app is None:
            return
        recipients = set(resolve_platform_admin_user_ids(access_token))
        if app.reviewed_by:                      # without a signed-in token the Super Admin list may be empty; the approver is always told
            recipients.add(app.reviewed_by)
        if not recipients:
            return
        stamp = app.portal_access_checked_at.isoformat() if app.portal_access_checked_at else ""
        deliver(db, recipients=sorted(recipients, key=str), emails=[], category="provider_portal_access_failed", title="Provider has no portal access",
                message="An approved provider could not be given Enterprise Admin access. Open the application and retry.", application_id=app.id,
                link=settings.PROVIDER_DEEP_LINK_SUPER_ADMIN.replace("{application_id}", str(app.id)), key=f"provider_portal_access_failed:{app.id}:{stamp}")


def portal_access_ready(application_id, status: str) -> None:
    _dispatch(_deliver_portal_ready, str(application_id), status)


def portal_access_failed(application_id, *, access_token: str | None = None) -> None:
    _dispatch(_deliver_portal_failed, str(application_id), access_token)


def send_expiry_reminders(db: Session, today: date | None = None) -> dict:
    """Approved and suspended providers whose registration, certification or ID expires within 30 (and again within 7) days."""
    today = today or datetime.utcnow().date()
    sent = 0
    for app in db.query(PhysicianApplication).filter(PhysicianApplication.status.in_(("approved", "suspended"))).all():
        for field, what in EXPIRY_FIELDS:
            expires = getattr(app, field)
            if expires is None:
                continue
            days = (expires - today).days
            if days < 0 or days > 30:
                continue
            window = 7 if days <= 7 else 30
            when = "today" if days == 0 else f"in {days} day{'s' if days != 1 else ''}"
            sent += deliver(db, recipients=[app.user_id], emails=[app.email] if app.email else [], category="provider_credential_expiring",
                            title="Expiring soon", message=f"Your {what} expires {when}. Send the renewed one to keep your account in good standing.",
                            application_id=app.id, link=_applicant_link(app.id), key=f"provider_expiry:{app.id}:{field}:{expires.isoformat()}:{window}")
    return {"sent": sent}
