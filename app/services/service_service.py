from uuid import UUID
from app.core.catalog_access import validate_catalog_write

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.enterprise_model import Enterprise
from app.models.location_model import EnterpriseLocation
from app.repository.query_utils import build_pagination_meta
from app.services import catalog_reviews, catalog_wishlist_service, currency_service
from app.repository.service_repo import (
    create_service,
    delete_service,
    get_service_by_id,
    get_services,
    update_service,
)
from app.schemas.service_schema import (
    ServiceDetailResponse,
    ServiceListItemResponse,
    ServicePaginatedResponse,
    ServiceResponse,
)
from app.services.response_mappers import (
    map_service_detail,
    map_service_list_item,
    map_service_write,
)


def _validate_references(db: Session, enterprise_id: UUID, location_id: UUID | None):
    enterprise = (
        db.query(Enterprise)
        .filter(
            Enterprise.id == enterprise_id,
            Enterprise.is_deleted.is_(False),
        )
        .first()
    )
    if not enterprise:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Enterprise not found",
        )

    if location_id:
        location = (
            db.query(EnterpriseLocation)
            .filter(
                EnterpriseLocation.id == location_id,
                EnterpriseLocation.enterprise_id == enterprise_id,
                EnterpriseLocation.is_deleted.is_(False),
            )
            .first()
        )
        if not location:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Location not found for this enterprise",
            )


def create_service_service(db: Session, service_data, *, access=None):
    validate_catalog_write(db, service_data.enterprise_id, service_data.tenant_id, access)
    currency_service.apply_listing_currency(db, service_data, creating=True)
    from app.services import tax_config as _tax_config
    _tax_config.apply_tax_class(db, service_data)
    _validate_references(db, service_data.enterprise_id, service_data.location_id)
    return ServiceResponse.model_validate(
        map_service_write(create_service(db, service_data))
    )


def _with_review_stats(card: dict, stat: tuple | None) -> dict:
    """The card's rating and review count come from the approved reviews (0 / 0 when there are none)."""
    average, count = stat or (None, 0)
    return {**card, "rating": average or 0, "reviews_count": count}


def get_services_service(
    db: Session,
    *,
    search: str | None = None,
    tenant_id: UUID | None = None,
    enterprise_id: UUID | None = None,
    category: str | None = None,
    location_id: UUID | None = None,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
    access=None,
    user: dict | None = None,
) -> ServicePaginatedResponse:
    items, total = get_services(
        db,
        search=search,
        tenant_id=tenant_id,
        enterprise_id=enterprise_id,
        category=category,
        location_id=location_id,
        status=status_filter,
        page=page,
        page_size=page_size,
        access=access,
    )
    stats = catalog_reviews.approved_stats(db, "service", [service.id for service in items])
    cards = [ServiceListItemResponse.model_validate(_with_review_stats(map_service_list_item(service), stats.get(service.id))) for service in items]
    return ServicePaginatedResponse(
        items=catalog_wishlist_service.mark_wishlisted(db, "service", user, cards),
        pagination=build_pagination_meta(total, page, page_size),
    )


def get_service_service(db: Session, service_id: UUID, *, access=None, user: dict | None = None) -> ServiceDetailResponse:
    service = get_service_by_id(db, service_id, access=access)
    if not service:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found",
        )

    detail = ServiceDetailResponse.model_validate(map_service_detail(service, db))
    return catalog_wishlist_service.mark_wishlisted(db, "service", user, [detail])[0]


def update_service_service(db: Session, service_id: UUID, update_data, *, access=None):
    service = get_service_by_id(db, service_id, include_deleted=True, access=access)
    if not service or service.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found",
        )

    validate_catalog_write(db, service.enterprise_id, update_data.tenant_id, access)
    currency_service.apply_listing_currency(db, update_data, creating=False)
    from app.services import tax_config as _tax_config
    _tax_config.apply_tax_class(db, update_data)
    location_id = update_data.location_id if update_data.location_id is not None else service.location_id
    _validate_references(db, service.enterprise_id, location_id)
    _check_capacity_not_below_bookings(db, service, update_data)
    meeting_fields = ("meeting_url", "meeting_provider", "meeting_passcode", "meeting_instructions")
    before = {f: getattr(service, f, None) for f in meeting_fields}

    updated = update_service(db, service, update_data)
    if any(getattr(updated, f, None) != before[f] for f in meeting_fields) and before["meeting_url"]:
        try:
            from app.services import service_booking_notifications

            service_booking_notifications.meeting_updated(db, updated)
        except Exception:
            import logging

            logging.getLogger(__name__).exception("meeting update notifications failed for service %s", service_id)
    return ServiceResponse.model_validate(map_service_write(updated))


def _check_capacity_not_below_bookings(db: Session, service, update_data) -> None:
    """A slot's capacity cannot drop below the seats already taken in an upcoming slot (confirmed bookings and live payment holds). Schedule, blocked dates
    and provider changes never cancel or move existing bookings; only this one change is refused, because it would overbook."""
    fields = update_data.model_fields_set if hasattr(update_data, "model_fields_set") else set()
    if "max_participants" not in fields:
        return
    from sqlalchemy import func as sa_func

    from app.models.service_booking_model import ServiceBooking
    from app.services import service_booking_slots as slots

    now = slots.now_utc()
    new_capacity = max(int(update_data.max_participants or 1), 1)
    taken = (db.query(sa_func.sum(ServiceBooking.participants)).filter(ServiceBooking.service_id == service.id, ServiceBooking.starts_at >= now, slots.holding_clause(now))
             .group_by(ServiceBooking.starts_at).order_by(sa_func.sum(ServiceBooking.participants).desc()).first())
    most = int(taken[0] or 0) if taken else 0
    if new_capacity < most:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "message": f"An upcoming slot already has {most} seats booked: the capacity cannot be lower than that", "code": "CAPACITY_BELOW_BOOKINGS", "booked": most})


def delete_service_service(db: Session, service_id: UUID, *, access=None):
    service = get_service_by_id(db, service_id, access=access)
    if not service:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Service not found",
        )

    validate_catalog_write(db, service.enterprise_id, None, access)
    return delete_service(db, service)


def _service_or_404(db: Session, service_id: UUID):
    service = get_service_by_id(db, service_id)
    if not service:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service not found")
    return service


def create_service_review_service(db: Session, service_id: UUID, data, current_user: dict, *, access_token: str | None = None):
    service = _service_or_404(db, service_id)
    # No booking/purchase record exists for Services today, so a service review is never verified.
    return catalog_reviews.upsert_review(
        db, "service", service, data, current_user, is_verified=False, access_token=access_token
    )


def list_service_reviews_service(db: Session, service_id: UUID, opts=None, current_user: dict | None = None):
    _service_or_404(db, service_id)
    return catalog_reviews.list_approved(db, "service", service_id, opts, current_user)


def get_my_service_review_service(db: Session, service_id: UUID, current_user: dict):
    _service_or_404(db, service_id)
    return catalog_reviews.my_review(db, "service", service_id, current_user)


def delete_service_review_service(db: Session, service_id: UUID, review_id: UUID, current_user: dict, *, access_token: str | None = None, reason: str | None = None):
    service = _service_or_404(db, service_id)
    return catalog_reviews.delete_review(db, "service", service, review_id, current_user, access_token=access_token, reason=reason)


def moderate_service_review_service(db: Session, service_id: UUID, review_id: UUID, action: str, access, *, access_token: str | None = None, actor: dict | None = None, reason: str | None = None):
    service = _service_or_404(db, service_id)
    return catalog_reviews.moderate_review(db, "service", service, review_id, action, access, access_token=access_token, actor=actor, reason=reason)
