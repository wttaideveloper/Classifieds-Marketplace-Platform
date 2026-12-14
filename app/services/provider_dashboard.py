"""The provider's web dashboard: one call that gathers what a Provider (or the Enterprise Admin of a one-person practice) needs on opening the app.

Everything is read from existing tables; nothing is stored here. A Provider sees their own appointments, services and conversations.
An Enterprise Admin sees the whole of their own business (tenant). Anyone else: 403.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.chat_model import Conversation
from app.models.notification_model import UserNotification
from app.models.service_booking_model import ServiceBooking, ServiceBookingReschedule
from app.models.service_model import Service, ServiceReview
from app.services import service_booking_slots as slots
from app.services.review_common import average_rating, parse_rating
from app.services.service_booking_service import Actor, _err, _stage_clause, expire_stale_holds

COUNTING = ("confirmed", "in_progress", "cancellation_requested")
PAID = ("paid", "partially_refunded")
NEXT_LIMIT = 5


def _local_day_bounds(tz_name: str | None) -> tuple[datetime, datetime, str]:
    """Start and end of today in the caller's zone, as naive UTC (how bookings are stored)."""
    try:
        zone = ZoneInfo(tz_name or "Asia/Kolkata")
    except Exception:
        raise _err(422, "INVALID_TIMEZONE", "timezone must be an IANA name such as Asia/Kolkata")
    start = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc).replace(tzinfo=None), end.astimezone(timezone.utc).replace(tzinfo=None), zone.key


def require_provider_or_admin(actor: Actor) -> None:
    if actor.role not in ("provider", "admin") or actor.tenant_id is None:
        raise _err(403, "PROVIDER_OR_ADMIN_ONLY", "The provider dashboard is for Providers and Enterprise Admins")


def scoped_bookings(db: Session, actor: Actor):
    """The bookings the caller may see: a Provider's own, or every booking of an Enterprise Admin's own business. Never another tenant's."""
    query = db.query(ServiceBooking).filter(ServiceBooking.tenant_id == actor.tenant_id)
    return query.filter(ServiceBooking.provider_user_id == actor.id) if actor.role == "provider" else query


def build(db: Session, actor: Actor, *, tz_name: str | None = None) -> dict:
    require_provider_or_admin(actor)
    expire_stale_holds(db)
    own = actor.role == "provider"
    day_start, day_end, zone = _local_day_bounds(tz_name)
    now = slots.now_utc()
    month_ago = now - timedelta(days=30)

    bookings = db.query(ServiceBooking).filter(ServiceBooking.tenant_id == actor.tenant_id)
    services = db.query(Service).filter(Service.tenant_id == actor.tenant_id, Service.is_deleted.is_(False))
    conversations = db.query(Conversation).filter(Conversation.tenant_id == actor.tenant_id, Conversation.is_deleted.is_(False), Conversation.status == "open")
    if own:
        bookings = bookings.filter(ServiceBooking.provider_user_id == actor.id)
        services = services.filter(Service.provider_user_id == actor.id)
        conversations = conversations.filter(Conversation.assigned_provider_id == actor.id)

    live = bookings.filter(ServiceBooking.status.in_(COUNTING))
    reschedules = (db.query(func.count(ServiceBookingReschedule.id)).join(ServiceBooking, ServiceBooking.id == ServiceBookingReschedule.booking_id)
                   .filter(ServiceBooking.tenant_id == actor.tenant_id, ServiceBookingReschedule.status == "pending", ServiceBookingReschedule.kind == "customer_request"))
    if own:
        reschedules = reschedules.filter(ServiceBooking.provider_user_id == actor.id)

    recent = bookings.filter(ServiceBooking.starts_at >= month_ago, ServiceBooking.starts_at <= now)
    by_status = dict(recent.with_entities(ServiceBooking.status, func.count(ServiceBooking.id)).group_by(ServiceBooking.status).all())
    earned = (recent.filter(ServiceBooking.payment_status.in_(PAID), ServiceBooking.status.in_(("completed", "in_progress", "confirmed")))
              .with_entities(ServiceBooking.currency, func.sum(ServiceBooking.amount)).group_by(ServiceBooking.currency).all())

    upcoming = live.filter(ServiceBooking.starts_at >= now).order_by(ServiceBooking.starts_at, ServiceBooking.id).limit(NEXT_LIMIT).all()
    service_ids = [s for (s,) in services.with_entities(Service.id).all()]
    ratings = []
    pending_reviews = 0
    if service_ids:
        for rating, status in db.query(ServiceReview.rating, ServiceReview.moderation_status).filter(ServiceReview.service_id.in_(service_ids)).all():
            if status == "approved" and parse_rating(rating) is not None:
                ratings.append(parse_rating(rating))
            elif status == "pending":
                pending_reviews += 1

    return {
        "scope": "provider" if own else "enterprise",
        "time_zone": zone,
        "generated_at": now,
        "appointments": {
            "today": live.filter(ServiceBooking.starts_at >= day_start, ServiceBooking.starts_at < day_end).count(),
            "next_7_days": live.filter(ServiceBooking.starts_at >= now, ServiceBooking.starts_at < now + timedelta(days=7)).count(),
            "waiting_for_payment": bookings.filter(_stage_clause("pending_payment")).count(),
            "cancellation_requests": bookings.filter(ServiceBooking.status == "cancellation_requested").count(),
            "reschedule_requests": reschedules.scalar() or 0,
            "next": [{"id": b.id, "reference": b.reference, "service_name": b.service.service_name if b.service else None, "customer_name": b.customer_name,
                      "starts_at": b.starts_at, "ends_at": b.ends_at, "delivery_mode": b.delivery_mode, "status": b.status, "free_consultation": bool(b.free_consultation)}
                     for b in upcoming],
        },
        "last_30_days": {
            "completed": by_status.get("completed", 0), "cancelled": by_status.get("cancelled", 0), "no_show": by_status.get("no_show", 0),
            "booked": sum(by_status.values()),
            "earned_by_currency": [{"currency": c, "amount": float(a or 0)} for c, a in sorted(earned, key=lambda r: r[0] or "") if c],
        },
        "services": {"active": services.filter(Service.status == slots.BOOKABLE_SERVICE_STATUS).count(), "total": len(service_ids)},
        "reviews": {"average_rating": average_rating(ratings), "approved": len(ratings), "awaiting_moderation": pending_reviews},
        "messages": {
            "open_conversations": conversations.count(),
            "unread_notifications": db.query(UserNotification).filter(UserNotification.user_id == actor.id, UserNotification.is_read.is_(False)).count(),
        },
    }
