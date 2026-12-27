"""The scheduled finance jobs.

    rates         fetch the latest exchange rates (a pinned manual rate is kept)
    payments      ask the gateway about payments whose answer was lost; close the ones nobody paid
    refunds       send refunds stuck at the gateway again; escalate the ones past their target time
    settlements   settle every business whose turn it is
    reminders     one reminder for each payment that failed and was not retried
    gateway       check every payment gateway in use still works; tell the Super Admins when that changes
    holds         free the seats of paid training checkouts whose payment hold ran out (training_holds)
    tax           send again the Stripe Tax transactions / reversals that failed; warn Finance of tax registrations about to expire
    calendar      write again the calendar entries that failed (Google / Outlook) and resend customer invitations that failed
    provider_expiry  30 and 7 day reminders for individual providers' registration, certification and ID expiry dates
    portal_access    approved providers still waiting for Enterprise Admin access in the identity service (off unless enabled)

They run on an in-process thread (like the training reminders: no Celery worker or beat is deployed) every
PAYMENT_JOBS_INTERVAL_SECONDS, and a Super Admin can run them by hand with POST /finance/jobs/run. With several workers, a
database lock lets only one of them run a round; every job is also safe to run twice.
"""
import logging
import threading
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings

logger = logging.getLogger(__name__)

JOBS = ("rates", "payments", "subscriptions", "refunds", "clearing", "settlements", "reminders", "gateway", "holds", "tax", "calendar", "provider_expiry", "portal_access")
LOCK_KEY = 7_204_001


def run_jobs(db: Session, which: tuple[str, ...] = JOBS, *, access_token: str | None = None, scheduled: bool = False) -> dict:
    from app.services import currency_service, payment_service, refund_service, settlement_service

    out: dict = {}
    for job in which:
        try:
            if job == "rates":
                out[job] = currency_service.refresh_rates(db, scheduled=True)
            elif job == "payments":
                out[job] = payment_service.reconcile_pending(db, access_token=access_token)
            elif job == "subscriptions":
                from app.services import billing_subscriptions
                out[job] = billing_subscriptions.run_due(db)
            elif job == "refunds":
                out[job] = {"retried": refund_service.retry_stuck(db), "escalated": refund_service.escalate_overdue(db, access_token=access_token)}
            elif job == "settlements":
                out[job] = settlement_service.run_due(db, scheduled=scheduled)
                from app.services import payment_payouts
                out[job]["payouts"] = payment_payouts.run_due(db, access_token=access_token)
            elif job == "clearing":
                from app.services import payment_clearing
                out[job] = payment_clearing.run_due(db)
            elif job == "reminders":
                out[job] = {"sent": payment_service.send_retry_reminders(db)}
            elif job == "gateway":
                from app.services import payment_gateway_health

                out[job] = payment_gateway_health.check(db, access_token=access_token)
            elif job == "holds":
                from app.services import event_holds, training_holds

                out[job] = {"training_orders_expired": training_holds.expire_stale(db, access_token=access_token),
                            "event_orders_expired": event_holds.expire_stale(db)}
            elif job == "tax":
                from app.services import tax_engine

                out[job] = {**tax_engine.retry_pending(db), "registrations_expiring": tax_engine.notify_expiring_registrations(db)}
            elif job == "calendar":
                from app.services import calendar_invites, calendar_sync

                out[job] = {"sync": calendar_sync.retry_failed(db), "invites": calendar_invites.retry_failed(db)}
            elif job == "provider_expiry":
                from app.services import provider_notifications

                out[job] = {**provider_notifications.send_expiry_reminders(db, access_token=access_token),
                            "emails_retried": provider_notifications.retry_failed_emails(db)}
            elif job == "portal_access":
                from app.services import provider_portal_access

                out[job] = provider_portal_access.run_due(db, access_token=access_token)
            else:
                out[job] = {"error": "unknown job"}
        except Exception as exc:
            db.rollback()
            logger.exception("payment job %s failed", job)
            out[job] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    return out


def _try_lock(db: Session) -> bool:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return True
    return bool(db.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar())


def _unlock(db: Session) -> None:
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
        db.commit()


def _loop(interval: int) -> None:
    from app.db.database import SessionLocal

    time.sleep(30)                              # let the app finish starting
    while True:
        try:
            with SessionLocal() as db:
                if _try_lock(db):
                    try:
                        result = run_jobs(db, scheduled=True)
                        logger.info("payment jobs: %s", result)
                    finally:
                        _unlock(db)
        except Exception:
            logger.exception("payment job round failed")
        time.sleep(interval)


def start_scheduler() -> threading.Thread | None:
    if not settings.payment_jobs_enabled:
        return None
    thread = threading.Thread(target=_loop, args=(settings.PAYMENT_JOBS_INTERVAL_SECONDS,), name="payment-jobs", daemon=True)
    thread.start()
    logger.info("Payment job scheduler started (every %ss)", settings.PAYMENT_JOBS_INTERVAL_SECONDS)
    return thread
