"""One timeline of an individual provider's application, for a Super Admin: status and verification decisions, document access, verification-fee
payments and notification attempts.

Read only, over records the platform only ever adds to (no API changes or removes them). The database itself does not forbid it.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from app.models.payment_model import Payment, PaymentTransaction
from app.models.physician_model import (
    PhysicianApplication, PhysicianApplicationEvent, ProviderDocument, ProviderDocumentAccess, ProviderNotificationAttempt,
)
from app.services.provider_verification_fee import PURCHASE_TYPE

SOURCES = ("application", "document", "payment", "notification")


def _entry(at, source: str, action: str, *, actor_id=None, actor_role=None, reason=None, **details) -> dict:
    return {"at": at, "source": source, "action": action, "actor_id": str(actor_id) if actor_id else None, "actor_role": actor_role, "reason": reason,
            "details": {k: v for k, v in details.items() if v is not None}}


def _application(db: Session, app: PhysicianApplication) -> list[dict]:
    rows = db.query(PhysicianApplicationEvent).filter_by(application_id=app.id).all()
    return [_entry(r.created_at, "application", r.action, actor_id=r.actor_id, actor_role=r.actor_role, reason=r.note, from_status=r.from_status, to_status=r.to_status)
            for r in rows]


def _document(db: Session, app: PhysicianApplication) -> list[dict]:
    rows = (db.query(ProviderDocumentAccess, ProviderDocument.kind).join(ProviderDocument, ProviderDocument.id == ProviderDocumentAccess.document_id)
            .filter(ProviderDocument.user_id == app.user_id).all())
    return [_entry(r.created_at, "document", r.action, actor_id=r.actor_id, actor_role=r.actor_role or ("system" if r.actor_id is None else None),
                   document_id=str(r.document_id), document_kind=kind, ip_address=r.ip_address) for r, kind in rows]


def _payment(db: Session, app: PhysicianApplication) -> list[dict]:
    rows = (db.query(PaymentTransaction, Payment.status).join(Payment, Payment.id == PaymentTransaction.payment_id)
            .filter(Payment.purchase_type == PURCHASE_TYPE, Payment.purchase_id == str(app.id)).all())
    return [_entry(r.created_at, "payment", r.kind, reason=r.error, payment_id=str(r.payment_id), status=r.status, payment_status=status,
                   amount=str(r.amount) if r.amount is not None else None, currency=r.currency) for r, status in rows]


def _notification(db: Session, app: PhysicianApplication) -> list[dict]:
    rows = db.query(ProviderNotificationAttempt).filter_by(application_id=app.id).all()
    return [_entry(r.created_at, "notification", f"notification_{r.result}", actor_id=r.actor_id, actor_role=r.actor_role, reason=r.error, event_type=r.event_type,
                   channel=r.channel, recipient_user_id=str(r.recipient_user_id) if r.recipient_user_id else None, recipient_email=r.recipient_email,
                   attempt=r.attempt, message=r.message) for r in rows]


def timeline(db: Session, app: PhysicianApplication, *, source: str | None, page: int, page_size: int) -> dict:
    readers = {"application": _application, "document": _document, "payment": _payment, "notification": _notification}
    entries = [entry for name, read in readers.items() if source in (None, name) for entry in read(db, app)]
    entries.sort(key=lambda e: e["at"], reverse=True)
    start = (page - 1) * page_size
    return {"application_id": UUID(str(app.id)), "items": entries[start:start + page_size], "total": len(entries), "page": page, "page_size": page_size}
