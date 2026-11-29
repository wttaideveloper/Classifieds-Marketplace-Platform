"""Is the payment gateway usable? A cheap authenticated call (PaymentGateway.health_check) run by the finance jobs and on demand.

The last result is kept in pay_platform_settings ("gateway_health"). Only a CHANGE notifies (bell + push, notification feed), to the Super Admins:

    payment_gateway_connection_failed   it could not be reached (timeout, network, the gateway's own error)
    payment_gateway_disconnected        it refused us or is not configured (keys missing, wrong or revoked)
    payment_gateway_restored            it works again

The gateway is platform-wide today (PAYMENT_GATEWAY), so the businesses are not told one by one; once gateways are assigned per business the
affected Enterprise Admins can be added here.
"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import settings
from app.services import platform_settings

logger = logging.getLogger(__name__)

KEY = "gateway_health"


def current(db: Session) -> dict:
    platform_settings.sync(db)
    stored = platform_settings.get(KEY) or {}
    provider = settings.PAYMENT_GATEWAY
    if stored.get("provider") != provider:
        stored = {}
    return {"provider": provider, "status": stored.get("status") or "unknown", "checked_at": stored.get("checked_at"), "since": stored.get("since"),
            "message": stored.get("message")}


def status_for_admins(db: Session, actor) -> dict:
    """What an admin may see: the gateway's name and whether it works. Never a key, secret or webhook secret."""
    state = current(db)
    label = {"ok": "Active", "connection_failed": "Connection Issue", "disconnected": "Connection Issue", "unknown": "Not checked yet"}[state["status"]]
    out = {"provider": state["provider"], "environment": "test" if state["provider"] == "test" else ("production" if settings.ENVIRONMENT == "production" else "sandbox"),
           "status": state["status"], "status_label": label, "checked_at": state["checked_at"], "since": state["since"]}
    if actor.is_super_admin:
        out["message"] = state["message"]
    return out


def check(db: Session, *, access_token: str | None = None) -> dict:
    from app.services.payment_gateways import get_gateway
    from app.services.payment_gateways.base import GatewayError

    now = datetime.utcnow().replace(microsecond=0).isoformat()
    try:
        get_gateway().health_check()
        status, message = "ok", None
    except GatewayError as exc:
        status = "connection_failed" if exc.retryable else "disconnected"
        message = f"{exc.code}: {exc.message}"
    except Exception as exc:                     # an unexpected failure is a connection problem, never an outage of the API itself
        status, message = "connection_failed", type(exc).__name__
    before = current(db)
    changed = before["status"] != status
    value = {"provider": settings.PAYMENT_GATEWAY, "status": status, "message": message, "checked_at": now,
             "since": now if changed or not before.get("since") else before["since"]}
    platform_settings.put(db, KEY, value, None)
    db.commit()
    if changed and not (before["status"] == "unknown" and status == "ok"):
        _notify(value, before["status"], access_token)
    return value


def _notify(value: dict, previous: str, access_token: str | None) -> None:
    from app.services import payment_notifications

    category = {"ok": "payment_gateway_restored", "connection_failed": "payment_gateway_connection_failed", "disconnected": "payment_gateway_disconnected"}[value["status"]]
    title = {"payment_gateway_restored": "Payment gateway working again", "payment_gateway_connection_failed": "Payment gateway connection failed",
             "payment_gateway_disconnected": "Payment gateway disconnected"}[category]
    text = {"payment_gateway_restored": f"{value['provider']} is accepting payments again.",
            "payment_gateway_connection_failed": f"{value['provider']} could not be reached. Customers may not be able to pay.",
            "payment_gateway_disconnected": f"{value['provider']} refused the connection or is not configured. Customers cannot pay until it is fixed."}[category]
    meta = {"entity_type": "payment_gateway", "entity_id": value["provider"], "provider": value["provider"], "status": value["status"],
            "previous_status": previous, "checked_at": value["checked_at"]}

    def deliver():
        from app.db.database import SessionLocal

        with SessionLocal() as db:
            payment_notifications._deliver(db, recipients=payment_notifications._platform_admins(access_token), category=category, title=title, message=text,
                                           metadata=meta, dedupe_key=f"{category}:{value['provider']}:{value['since']}")

    payment_notifications._dispatch(deliver)
