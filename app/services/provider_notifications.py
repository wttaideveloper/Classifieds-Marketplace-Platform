"""Notifications about individual provider applications, and the 30 / 7 day expiry reminders.

Privacy: a message never carries an ID or licence number, a document, a link to one, or the reviewer's note (which may quote them). It says what
happened and sends the reader to the application. The one exception to "no reviewer text" is `notification_reason`, which the reviewer writes to be
sent and which is screened first. In-app and push go through the platform feed; e-mail goes over the platform SMTP settings.
Sent after the change is committed, from a background thread; a delivery failure never breaks the request. Each is claimed once by a unique key.
Every attempt on every channel is recorded (provider_notification_attempts); a failed e-mail is retried by the provider_expiry job.
"""
from __future__ import annotations

import hashlib
import logging
import threading
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, exists
from sqlalchemy.orm import Session, aliased

from app.core.config import settings
from app.models.notification_model import NotificationLog
from app.models.physician_model import PhysicianApplication, ProviderNotificationAttempt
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


def _send_email(address: str, title: str, message: str) -> str:
    """sent | failed | skipped (no SMTP account configured)."""
    from app.services.notification_delivery_service import _send_email_notification

    if not (address and settings.email_user and settings.email_pass):
        return "skipped"
    return "sent" if _send_email_notification(address, title, message) else "failed"


def _record(db: Session, **values) -> None:
    """Keeping the record never undoes or blocks the delivery it describes."""
    try:
        db.add(ProviderNotificationAttempt(**values))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("delivery record of %s not saved", values.get("delivery_key"))


def _email(db: Session, *, attempt: int = 1, **record) -> None:
    error = None
    try:
        result = _send_email(record["recipient_email"], record["subject"], record["message"]) or "sent"
    except Exception as exc:
        result, error = "failed", type(exc).__name__
    error = error or {"failed": "The mail server did not accept the message", "skipped": "No SMTP account is configured"}.get(result)
    _record(db, channel="email", attempt=attempt, result=result, error=error, **record)


def _record_feed(db: Session, notification, record: dict) -> None:
    """The platform feed writes its own per-channel log; copy it so one application's trail has everything."""
    if notification is None:
        return
    try:
        logs = [(log.channel, log.status, log.recipient_id, log.error_message)
                for log in db.query(NotificationLog).filter(NotificationLog.notification_id == notification.id).all()]
    except Exception:
        db.rollback()
        logger.exception("channel log of %s not read", record["delivery_key"])
        return
    for channel, status, recipient, error in logs:
        _record(db, channel=channel, result=status, recipient_user_id=recipient, error=(error or None) and error[:255], attempt=1, **record)


def deliver(db: Session, *, recipients: list[UUID], emails: list[str], category: str, title: str, message: str, application_id: UUID, link: str, key: str,
            actor: tuple = (None, "system")) -> bool:
    """One notification, once. False when it had already been sent or could not be."""
    from app.services.notification_service import create_automatic_notification

    if not notification_idempotency.claim(db, key):
        return False
    record = {"application_id": application_id, "delivery_key": key[:255], "event_type": category, "actor_id": actor[0], "actor_role": actor[1],
              "subject": title, "message": message}
    notification = None
    try:
        if recipients:
            notification = create_automatic_notification(
                db, title=title, message=message, category=category, user_ids=recipients, tenant_id=None, channels=["in_app", "push"],
                metadata={"category": category, "entity_type": "provider_application", "entity_id": str(application_id),
                          "application_id": str(application_id), "deep_link": link})
    except Exception as exc:
        logger.exception("%s not delivered in app (%s)", category, key)
        db.rollback()
        notification_idempotency.release(db, key)
        _record(db, channel="in_app", attempt=1, result="failed", error=type(exc).__name__, **record)
        return False
    _record_feed(db, notification, record)
    for address in emails:
        _email(db, recipient_email=address, **record)
    return True


def retry_failed_emails(db: Session, now: datetime | None = None, limit: int = 50) -> int:
    """Sends again each e-mail whose latest attempt failed, waiting 5, 10, 20 ... minutes, up to PROVIDER_EMAIL_MAX_ATTEMPTS in all."""
    now = now or datetime.utcnow()
    Attempt, later = ProviderNotificationAttempt, aliased(ProviderNotificationAttempt)
    superseded = exists().where(and_(later.delivery_key == Attempt.delivery_key, later.channel == "email",
                                     later.recipient_email == Attempt.recipient_email, later.attempt > Attempt.attempt))
    rows = (db.query(Attempt).filter(Attempt.channel == "email", Attempt.result == "failed", Attempt.attempt < settings.PROVIDER_EMAIL_MAX_ATTEMPTS, ~superseded)
            .order_by(Attempt.created_at).limit(limit).all())
    due = [{"application_id": r.application_id, "delivery_key": r.delivery_key, "event_type": r.event_type, "actor_id": r.actor_id, "actor_role": r.actor_role,
            "subject": r.subject, "message": r.message, "recipient_email": r.recipient_email, "attempt": r.attempt + 1}
           for r in rows if r.created_at <= now - timedelta(minutes=5 * 2 ** (r.attempt - 1))]
    sent = 0
    for record in due:
        who = hashlib.sha1(f"{record['delivery_key']}|{record['recipient_email']}".encode()).hexdigest()
        if notification_idempotency.claim(db, f"provider_email_retry:{who}:{record['attempt']}"):      # two workers never send the same attempt
            _email(db, **record)
            sent += 1
    return sent


def _admin_emails(access_token: str | None) -> list[str]:
    from app.services.event_notification_service import resolve_platform_admin_emails

    configured = {a.strip().lower() for a in settings.PROVIDER_ADMIN_ALERT_EMAILS.split(",") if a.strip()}
    try:
        configured |= set(resolve_platform_admin_emails(access_token))
    except Exception:
        logger.exception("Platform Admin addresses could not be read from the identity directory")
    return sorted(configured)


def _applicant_link(app_id) -> str:
    return settings.PROVIDER_DEEP_LINK_APPLICANT.replace("{application_id}", str(app_id))


def _deliver_status(application_id: str, what: str, access_token: str | None, reason: str | None = None) -> None:
    from app.db.database import SessionLocal

    with SessionLocal() as db:
        app = db.get(PhysicianApplication, UUID(application_id))
        if app is None:
            return
        at = app.submitted_at if what == "submitted" else app.reviewed_at
        stamp = at.isoformat() if at else ""
        title, message = APPLICANT[what]
        if reason:
            message = f"{message} Reason given by the reviewer: {reason}"
        actor = (app.user_id, "applicant") if what == "submitted" else (app.reviewed_by, "super_admin")
        deliver(db, recipients=[app.user_id], emails=[app.email] if app.email else [], category=f"provider_application_{what}", title=title, message=message,
                application_id=app.id, link=_applicant_link(app.id), key=f"provider_application_{what}:{app.id}:{stamp}", actor=actor)
        if what == "submitted":
            from app.services.event_notification_service import resolve_platform_admin_user_ids

            deliver(db, recipients=resolve_platform_admin_user_ids(access_token), emails=_admin_emails(access_token), category="provider_application_queued",
                    title="New provider application", message="A provider application is waiting for review.", application_id=app.id,
                    link=settings.PROVIDER_DEEP_LINK_SUPER_ADMIN.replace("{application_id}", str(app.id)),
                    key=f"provider_application_queued:{app.id}:{stamp}", actor=actor)


def notify(application_id, what: str, *, access_token: str | None = None, reason: str | None = None) -> None:
    """Call after the change has been committed."""
    _dispatch(_deliver_status, str(application_id), what, access_token, reason)


def _deliver_portal_ready(application_id: str, status: str) -> None:
    from app.db.database import SessionLocal

    with SessionLocal() as db:
        app = db.get(PhysicianApplication, UUID(application_id))
        if app is None:
            return
        message = ("Your Enterprise Admin access is ready. Sign out and sign in again to use it." if status == "active" else
                   "Your Enterprise Admin access has been set up. Accept the invitation sent to your sign-in e-mail if you received one, then sign in.")
        deliver(db, recipients=[app.user_id], emails=[app.email] if app.email else [], category="provider_portal_access_ready", title="Enterprise Admin access",
                message=message, application_id=app.id, link=_applicant_link(app.id), key=f"provider_portal_access_ready:{app.id}:{status}")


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


def send_expiry_reminders(db: Session, today: date | None = None, *, access_token: str | None = None) -> dict:
    """Approved and suspended providers whose registration, certification or ID expires within 30 (and again within 7) days. The Platform Admins are
    told too: those in the identity directory, the approver, and PROVIDER_ADMIN_ALERT_EMAILS."""
    from app.services.event_notification_service import resolve_platform_admin_user_ids

    today = today or datetime.utcnow().date()
    sent = admins_sent = 0
    admins = None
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
            if admins is None:
                admins = (resolve_platform_admin_user_ids(access_token), _admin_emails(access_token))
            recipients = set(admins[0]) | ({app.reviewed_by} if app.reviewed_by else set())
            if recipients or admins[1]:
                admins_sent += deliver(db, recipients=sorted(recipients, key=str), emails=admins[1], category="provider_credential_expiring_admin",
                                       title="A provider's document is expiring", message=f"An individual provider's {what} expires {when}. Open the application to follow up.",
                                       application_id=app.id, link=settings.PROVIDER_DEEP_LINK_SUPER_ADMIN.replace("{application_id}", str(app.id)),
                                       key=f"provider_expiry_admin:{app.id}:{field}:{expires.isoformat()}:{window}")
    return {"sent": sent, "admins_sent": admins_sent}
