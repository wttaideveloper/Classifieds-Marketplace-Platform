"""Who a hand-written notification may be sent to (POST/PUT/DELETE /notifications...).

``admin`` is an Enterprise Admin (the business owner) and ``provider`` its staff: both are limited to their own business. Only an active Platform
Super Admin reaches further. The business is derived on the server (``caller_tenant``), never taken from the request.

"Your business's people" are its members (the identity service) and anyone whose own action links them to it: a cart order, a completed payment, a
booking they made, an enrolment or a registration. A manual booking or an unpaid payment request does not count, because the business writes the
user id there itself.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.tenant_scope import caller_tenant
from app.models.cart_model import Order
from app.models.enterprise_model import Enterprise
from app.models.event_aux_models import EventRegistration
from app.models.event_model import Event
from app.models.payment_model import Payment
from app.models.service_booking_model import ServiceBooking
from app.models.training_model import Training, TrainingEnrolment
from app.services import super_admin_identity
from app.services.invigorate_auth_client import member_application_user_id

PAID_STATUSES = ("succeeded", "partially_refunded", "refunded")


def is_platform_super_admin(current_user: dict, access_token: str | None) -> bool:
    return super_admin_identity.resolve_platform_super_admin_user(current_user, access_token=access_token) is not None


def sender_tenant(db: Session, current_user: dict, requested: UUID | None, access_token: str | None) -> UUID | None:
    """The business this send or record belongs to. 403 when a tenant user names another business, or has none."""
    own = caller_tenant(db, current_user, access_token)
    if own and requested in (None, UUID(own)):
        return UUID(own)
    if is_platform_super_admin(current_user, access_token):
        return requested or (UUID(own) if own else None)
    detail = "Cannot send or manage notifications for another business." if own else "Your business could not be determined. Sign in again."
    raise HTTPException(status_code=403, detail=detail)


def _customers(db: Session, tenant_id: UUID, ids: set[UUID]) -> set[UUID]:
    enterprises = db.query(Enterprise.id).filter(Enterprise.tenant_id == tenant_id)

    def owned(model):
        return or_(model.tenant_id == tenant_id, model.tenant_id.is_(None) & model.enterprise_id.in_(enterprises))

    queries = (
        db.query(Order.user_id).filter(Order.tenant_id == tenant_id, Order.user_id.in_(ids)),
        db.query(Payment.customer_user_id).filter(Payment.tenant_id == tenant_id, Payment.status.in_(PAID_STATUSES), Payment.customer_user_id.in_(ids)),
        db.query(ServiceBooking.customer_user_id).filter(
            ServiceBooking.tenant_id == tenant_id, ServiceBooking.created_by == ServiceBooking.customer_user_id, ServiceBooking.customer_user_id.in_(ids)),
        db.query(TrainingEnrolment.user_id).join(Training, Training.id == TrainingEnrolment.training_id).filter(owned(Training), TrainingEnrolment.user_id.in_(ids)),
        db.query(EventRegistration.user_id).join(Event, Event.id == EventRegistration.event_id).filter(owned(Event), EventRegistration.user_id.in_(ids)),
    )
    return {row[0] for query in queries for row in query.distinct()}


def require_recipients_in_business(db: Session, current_user: dict, tenant_id: UUID | None, user_ids, access_token: str | None) -> None:
    """403 unless every recipient belongs to ``tenant_id``. All or nothing: a list is never silently shortened."""
    outside = set(user_ids) - {UUID(str(current_user["id"]))}
    if outside and tenant_id is not None:
        outside -= _customers(db, tenant_id, outside)
        if outside:
            from app.services import event_notification_service    # imported here: it imports the notification service, which imports us

            members, _source = event_notification_service.owning_tenant_users(tenant_id, access_token)
            outside -= {member_application_user_id(member) for member in members}
    if not outside or is_platform_super_admin(current_user, access_token):
        return
    raise HTTPException(status_code=403, detail={
        "code": "RECIPIENTS_NOT_IN_YOUR_BUSINESS",
        "message": "Some recipients could not be confirmed as members or customers of your business, so nothing was sent.",
        "user_ids": sorted(str(user_id) for user_id in outside),
    })
