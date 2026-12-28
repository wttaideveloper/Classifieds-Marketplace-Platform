from uuid import UUID

from sqlalchemy.orm import Session, joinedload

from app.models.enterprise_model import Enterprise
from app.models.event_model import Event
from app.models.location_model import EnterpriseLocation
from app.models.product_model import Product
from app.models.service_model import Service
from app.repository.query_utils import (
    apply_ilike_search,
    apply_soft_delete_filter,
    build_pagination_meta,
    paginate_query,
)
from app.schemas.enterprise_schema import EnterpriseListItemResponse, EnterprisePaginatedResponse
from app.schemas.event_schema import EventListItemResponse, EventPaginatedResponse
from app.schemas.product_schema import ProductListItemResponse, ProductPaginatedResponse
from app.schemas.service_schema import ServiceListItemResponse, ServicePaginatedResponse
from app.services import catalog_reviews, catalog_wishlist_service, product_availability
from app.services.response_mappers import (
    map_enterprise_list_item,
    map_event_list_item,
    map_product_list_item,
    map_service_list_item,
)


def search_enterprises_service(
    db: Session,
    *,
    query: str | None = None,
    tenant_id: UUID | None = None,
    enterprise_id: UUID | None = None,
    category: str | None = None,
    city: str | None = None,
    status_filter: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    page: int = 1,
    page_size: int = 20,
) -> EnterprisePaginatedResponse:
    db_query = db.query(Enterprise).distinct()
    db_query = apply_soft_delete_filter(db_query, Enterprise, False)

    if enterprise_id:
        db_query = db_query.filter(Enterprise.id == enterprise_id)
    if tenant_id:
        db_query = db_query.filter(Enterprise.tenant_id == tenant_id)
    if category:
        db_query = db_query.filter(Enterprise.business_category == category)
    if status_filter:
        db_query = db_query.filter(Enterprise.status == status_filter)
    if city:
        db_query = db_query.outerjoin(
            EnterpriseLocation,
            (EnterpriseLocation.enterprise_id == Enterprise.id)
            & (EnterpriseLocation.is_deleted.is_(False)),
        ).filter(EnterpriseLocation.city.ilike(f"%{city.strip()}%"))
    if query:
        db_query = apply_ilike_search(
            db_query,
            [
                Enterprise.business_short_name,
                Enterprise.business_legal_name,
                Enterprise.business_description,
                Enterprise.business_email,
                Enterprise.business_category,
                Enterprise.tagline,
            ],
            query,
        )

    db_query = db_query.order_by(Enterprise.created_at.desc())
    items, total = paginate_query(db_query, page, page_size)
    return EnterprisePaginatedResponse(
        items=[
            EnterpriseListItemResponse.model_validate(
                map_enterprise_list_item(
                    item, db, user_lat=latitude, user_lng=longitude
                )
            )
            for item in items
        ],
        pagination=build_pagination_meta(total, page, page_size),
    )


def search_products_service(
    db: Session,
    *,
    query: str | None = None,
    tenant_id: UUID | None = None,
    enterprise_id: UUID | None = None,
    category: str | None = None,
    city: str | None = None,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
    ship_country: str | None = None,
    display_currency: str | None = None,
    user: dict | None = None,
    access=None,
) -> ProductPaginatedResponse:
    db_query = (
        db.query(Product)
        .options(joinedload(Product.enterprise))
    )
    db_query = apply_soft_delete_filter(db_query, Product, False)
    db_query = product_availability.only_visible_in_search(db_query, access)
    db_query = product_availability.only_shippable(db_query, ship_country)

    if tenant_id:
        db_query = db_query.filter(Product.tenant_id == tenant_id)
    if enterprise_id:
        db_query = db_query.filter(Product.enterprise_id == enterprise_id)
    if category:
        db_query = db_query.filter(Product.product_category == category)
    if status_filter:
        db_query = db_query.filter(Product.status == status_filter)
    if city:
        db_query = db_query.outerjoin(
            EnterpriseLocation,
            Product.location_id == EnterpriseLocation.id,
        ).filter(EnterpriseLocation.city.ilike(f"%{city.strip()}%"))
    if query:
        db_query = apply_ilike_search(
            db_query,
            [
                Product.product_name,
                Product.product_description,
                Product.product_category,
                Product.sku,
            ],
            query,
        )

    db_query = db_query.order_by(Product.created_at.desc())
    items, total = paginate_query(db_query, page, page_size)
    stats = catalog_reviews.approved_stats(db, "product", [item.id for item in items])
    cards = [ProductListItemResponse.model_validate(_with_review_stats(map_product_list_item(item), stats.get(item.id))) for item in items]
    return ProductPaginatedResponse(
        items=product_availability.for_buyer(db, catalog_wishlist_service.mark_wishlisted(db, "product", user, cards), country=ship_country, display_currency=display_currency),
        pagination=build_pagination_meta(total, page, page_size),
    )


def _with_review_stats(card: dict, stat: tuple | None) -> dict:
    """Rating and review count from the approved reviews (0 / 0 when there are none)."""
    average, count = stat or (None, 0)
    return {**card, "rating": average or 0, "reviews_count": count}


def search_services_service(
    db: Session,
    *,
    query: str | None = None,
    tenant_id: UUID | None = None,
    enterprise_id: UUID | None = None,
    category: str | None = None,
    city: str | None = None,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
    user: dict | None = None,
) -> ServicePaginatedResponse:
    db_query = (
        db.query(Service)
        .options(joinedload(Service.enterprise))
    )
    db_query = apply_soft_delete_filter(db_query, Service, False)

    if tenant_id:
        db_query = db_query.filter(Service.tenant_id == tenant_id)
    if enterprise_id:
        db_query = db_query.filter(Service.enterprise_id == enterprise_id)
    if category:
        db_query = db_query.filter(Service.service_category == category)
    if status_filter:
        db_query = db_query.filter(Service.status == status_filter)
    if city:
        db_query = db_query.outerjoin(
            EnterpriseLocation,
            Service.location_id == EnterpriseLocation.id,
        ).filter(EnterpriseLocation.city.ilike(f"%{city.strip()}%"))
    if query:
        db_query = apply_ilike_search(
            db_query,
            [
                Service.service_name,
                Service.service_description,
                Service.service_category,
                Service.provider_name,
                Service.instructor_name,
            ],
            query,
        )

    db_query = db_query.order_by(Service.created_at.desc())
    items, total = paginate_query(db_query, page, page_size)
    stats = catalog_reviews.approved_stats(db, "service", [item.id for item in items])
    cards = [ServiceListItemResponse.model_validate(_with_review_stats(map_service_list_item(item), stats.get(item.id))) for item in items]
    return ServicePaginatedResponse(
        items=catalog_wishlist_service.mark_wishlisted(db, "service", user, cards),
        pagination=build_pagination_meta(total, page, page_size),
    )


def search_events_service(
    db: Session,
    *,
    query: str | None = None,
    tenant_id: UUID | None = None,
    enterprise_id: UUID | None = None,
    category: str | None = None,
    city: str | None = None,
    status_filter: str | None = None,
    delivery_mode: str | None = None,
    page: int = 1,
    page_size: int = 20,
    viewer=None,
) -> EventPaginatedResponse:
    from app.repository.event_repo import EventViewer, event_visibility_filter
    from app.services.event_service import _redact_event_data, _registered_event_ids

    viewer = viewer or EventViewer()  # no viewer == anonymous public reader (published only)
    db_query = db.query(Event).options(joinedload(Event.enterprise))
    db_query = apply_soft_delete_filter(db_query, Event, False)
    visibility = event_visibility_filter(viewer)
    if visibility is not None:
        db_query = db_query.filter(visibility)

    if tenant_id:
        db_query = db_query.filter(Event.tenant_id == tenant_id)
    if enterprise_id:
        db_query = db_query.filter(Event.enterprise_id == enterprise_id)
    if category:
        db_query = db_query.filter(Event.category == category)
    if status_filter:
        db_query = db_query.filter(Event.status == status_filter)
    if delivery_mode:
        db_query = db_query.filter(Event.delivery_mode == delivery_mode)
    if city:
        db_query = db_query.outerjoin(
            EnterpriseLocation,
            Event.location_id == EnterpriseLocation.id,
        ).filter(EnterpriseLocation.city.ilike(f"%{city.strip()}%"))
    if query:
        db_query = apply_ilike_search(
            db_query,
            [Event.title, Event.description, Event.category, Event.subcategory],
            query,
        )

    db_query = db_query.order_by(Event.created_at.desc())
    items, total = paginate_query(db_query, page, page_size)
    registered = _registered_event_ids(db, (viewer.user or {}).get("email"), [e.id for e in items])   # one query for the page
    return EventPaginatedResponse(
        items=[
            EventListItemResponse.model_validate(
                {**_redact_event_data(map_event_list_item(item), item, viewer), "registration_status": item.id in registered}
            )
            for item in items
        ],
        pagination=build_pagination_meta(total, page, page_size),
    )


def search_programs_service(db: Session, *, query=None, tenant_id=None, enterprise_id=None, category=None, city=None, status_filter=None, page=1, page_size=20):
    from app.models.program_model import Program
    from app.schemas.program_schema import ProgramListItemResponse, ProgramPaginatedResponse
    from app.services.response_mappers import map_program_list_item
    db_query=db.query(Program).options(joinedload(Program.enterprise))
    db_query=apply_soft_delete_filter(db_query, Program, False)
    if tenant_id: db_query=db_query.filter(Program.tenant_id==tenant_id)
    if enterprise_id: db_query=db_query.filter(Program.enterprise_id==enterprise_id)
    if category: db_query=db_query.filter(Program.category==category)
    if status_filter: db_query=db_query.filter(Program.status==status_filter)
    if city: db_query=db_query.outerjoin(EnterpriseLocation, Program.location_id==EnterpriseLocation.id).filter(EnterpriseLocation.city.ilike(f"%{city.strip()}%"))
    if query: db_query=apply_ilike_search(db_query, [Program.title, Program.description, Program.category], query)
    db_query=db_query.order_by(Program.created_at.desc())
    items,total=paginate_query(db_query, page, page_size)
    return ProgramPaginatedResponse(items=[ProgramListItemResponse.model_validate(map_program_list_item(i)) for i in items], pagination=build_pagination_meta(total, page, page_size))

def search_trainings_service(
    db: Session,
    *,
    query: str | None = None,
    tenant_id: UUID | None = None,
    enterprise_id: UUID | None = None,
    category: str | None = None,
    city: str | None = None,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> "TrainingPaginatedResponse":
    from app.models.training_model import Training
    from app.schemas.training_schema import TrainingListItemResponse, TrainingPaginatedResponse
    from app.services.response_mappers import map_training_list_item

    db_query = db.query(Training).options(joinedload(Training.enterprise))
    db_query = apply_soft_delete_filter(db_query, Training, False)
    if tenant_id: db_query = db_query.filter(Training.tenant_id == tenant_id)
    if enterprise_id: db_query = db_query.filter(Training.enterprise_id == enterprise_id)
    if category: db_query = db_query.filter(Training.category == category)
    if status_filter: db_query = db_query.filter(Training.status == status_filter)
    if city:
        db_query = db_query.outerjoin(EnterpriseLocation, Training.location_id == EnterpriseLocation.id).filter(EnterpriseLocation.city.ilike(f"%{city.strip()}%"))
    if query:
        from sqlalchemy import String, cast
        # Training.tags is a JSONB string array (["yoga", "wellness"]). Casting
        # to text and reusing the same ILIKE substring match as the other
        # fields is dialect-portable (Postgres in prod, SQLite in tests) and
        # correctly satisfies "word/phrase contained in a tag" — any substring
        # of a tag's characters is also a substring of the serialized array.
        db_query = apply_ilike_search(
            db_query,
            [Training.title, Training.description, Training.category, cast(Training.tags, String)],
            query,
        )
    db_query = db_query.order_by(Training.created_at.desc())
    items, total = paginate_query(db_query, page, page_size)
    from app.services.training_access import Viewer, listing

    viewer = Viewer(db, None)                          # discovery results never carry joining details
    return TrainingPaginatedResponse(items=[TrainingListItemResponse.model_validate(listing(viewer, i, map_training_list_item(i))) for i in items],
                                     pagination=build_pagination_meta(total, page, page_size))
