from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.repository.enterprise_repo import (
    create_enterprise,
    delete_enterprise,
    get_enterprise_by_email,
    get_enterprise_by_id,
    get_enterprises,
    update_enterprise,
)
from app.repository.query_utils import build_pagination_meta
from app.services import currency_service
from app.schemas.enterprise_schema import (
    EnterpriseDetailResponse,
    EnterpriseListItemResponse,
    EnterprisePaginatedResponse,
    EnterpriseResponse,
)
from app.services.catalog_enrichment import enrich_enterprise_list_fields_batch
from app.services.response_mappers import (
    map_enterprise_detail,
    map_enterprise_list_item,
    map_enterprise_write,
)


def _check_base_currency(db: Session, data) -> None:
    """A base currency must be one the platform has enabled; stored in capitals."""
    if getattr(data, "base_currency", None):
        data.base_currency = currency_service.require_active_currency(db, data.base_currency).code


def create_enterprise_service(db: Session, enterprise_data):
    existing = get_enterprise_by_email(db, enterprise_data.business_email)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Business email already exists",
        )
    _check_base_currency(db, enterprise_data)

    return EnterpriseResponse.model_validate(
        map_enterprise_write(create_enterprise(db, enterprise_data))
    )


def get_all_enterprises_service(
    db: Session,
    *,
    search: str | None = None,
    status_filter: str | None = None,
    tenant_id: UUID | None = None,
    page: int = 1,
    page_size: int = 20,
    latitude: float | None = None,
    longitude: float | None = None,
) -> EnterprisePaginatedResponse:
    items, total = get_enterprises(
        db,
        search=search,
        status=status_filter,
        tenant_id=tenant_id,
        page=page,
        page_size=page_size,
    )
    enrichment_by_id = enrich_enterprise_list_fields_batch(
        db, [enterprise.id for enterprise in items], user_lat=latitude, user_lng=longitude
    )
    return EnterprisePaginatedResponse(
        items=[
            EnterpriseListItemResponse.model_validate(
                map_enterprise_list_item(
                    enterprise,
                    db,
                    user_lat=latitude,
                    user_lng=longitude,
                    enrichment=enrichment_by_id.get(enterprise.id),
                )
            )
            for enterprise in items
        ],
        pagination=build_pagination_meta(total, page, page_size),
    )


def get_enterprise_service(
    db: Session,
    enterprise_id: UUID,
    *,
    latitude: float | None = None,
    longitude: float | None = None,
) -> EnterpriseDetailResponse:
    enterprise = get_enterprise_by_id(db, enterprise_id)
    if not enterprise:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Enterprise not found",
        )

    return EnterpriseDetailResponse.model_validate(
        map_enterprise_detail(
            enterprise,
            db,
            user_lat=latitude,
            user_lng=longitude,
        )
    )


def update_enterprise_service(db: Session, enterprise_id: UUID, update_data):
    enterprise = get_enterprise_by_id(db, enterprise_id, include_deleted=True)
    if not enterprise or enterprise.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Enterprise not found",
        )
    _check_base_currency(db, update_data)

    return EnterpriseResponse.model_validate(
        map_enterprise_write(update_enterprise(db, enterprise, update_data))
    )


def delete_enterprise_service(db: Session, enterprise_id: UUID):
    enterprise = get_enterprise_by_id(db, enterprise_id)
    if not enterprise:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Enterprise not found",
        )

    return delete_enterprise(db, enterprise)
