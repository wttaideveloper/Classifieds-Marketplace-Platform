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
from app.core.tenant_scope import NOT_YOURS, caller_tenant
from app.core.config import settings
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


def _caller_business(db: Session, current_user: dict | None, access_token: str | None) -> str | None:
    """The signed-in caller's own business id, derived on the server; None when the caller is not single-tenant (a Super Admin, or an internal call that
    passes no user). A tenant staff member whose business cannot be determined gets 403, never a pass."""
    if current_user is None or str(current_user.get("role") or "").lower() == "super_admin":
        return None
    tenant = caller_tenant(db, current_user, access_token)
    if not tenant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your business could not be determined. Sign in again")
    return tenant


def _require_no_pending_form(db: Session, tenant: UUID, access_token: str | None) -> None:
    """A business that must fill in a chosen setup form, or is waiting for one, cannot get its first Enterprise by this route instead."""
    from app.models.enterprise_model import Enterprise
    from app.services import enterprise_form_gate as form_gate

    if db.query(Enterprise.id).filter(Enterprise.tenant_id == tenant).first() is not None:
        return
    profile = None
    if settings.ENTERPRISE_FORM_REQUIRED_FROM and access_token:
        from app.services.invigorate_auth_client import fetch_tenant_me_profile

        profile = fetch_tenant_me_profile(access_token)
    form, _ = form_gate.decide(db, tenant, profile)
    if form != form_gate.BASIC:
        raise HTTPException(status_code=409, detail={"code": "SETUP_FORM_REQUIRED", "message": "Set up your Enterprise from the setup screen (POST /enterprises/me/setup-form)."})


def create_enterprise_service(db: Session, enterprise_data, current_user: dict | None = None, access_token: str | None = None):
    tenant = _caller_business(db, current_user, access_token)
    if tenant is not None:
        enterprise_data.tenant_id = UUID(tenant)        # a tenant in the body never wins: a business creates only under itself
        _require_no_pending_form(db, UUID(tenant), access_token)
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


def update_enterprise_service(db: Session, enterprise_id: UUID, update_data, current_user: dict | None = None, access_token: str | None = None):
    enterprise = get_enterprise_by_id(db, enterprise_id, include_deleted=True)
    if not enterprise or enterprise.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Enterprise not found",
        )
    tenant = _caller_business(db, current_user, access_token)
    if tenant is not None:
        if str(enterprise.tenant_id) != tenant:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_YOURS)
        if update_data.tenant_id is not None and str(update_data.tenant_id) != tenant:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_YOURS)     # an Enterprise cannot be handed to another business
    _check_base_currency(db, update_data)

    return EnterpriseResponse.model_validate(
        map_enterprise_write(update_enterprise(db, enterprise, update_data))
    )


def delete_enterprise_service(db: Session, enterprise_id: UUID, current_user: dict | None = None, access_token: str | None = None):
    enterprise = get_enterprise_by_id(db, enterprise_id)
    if not enterprise:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Enterprise not found",
        )
    tenant = _caller_business(db, current_user, access_token)
    if tenant is not None and str(enterprise.tenant_id) != tenant:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_YOURS)

    return delete_enterprise(db, enterprise)
